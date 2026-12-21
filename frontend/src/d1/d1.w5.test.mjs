/**
 * D2 W5 component + interleaving regressions (engineering spec §6 G12–G13,
 * product spec §9–11), hardened after the Codex W5 review R01–R13.
 *
 * These execute the real SFC script setups (AI task panel, candidate preview,
 * AI settings, class game config, App close task choice / live-task probe,
 * editor adopt gating) in memory with real Vue refs/watchers and a controlled
 * API layer. They are not real-WebView2 operations; the real window checks stay
 * separate (desktop/d2_w5_window.py + verify_d2_w5_window.py).
 *
 * Run with:  node src/d1/d1.w5.test.mjs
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

const liveHarnesses = []

class StubApiError extends Error {
  constructor(status, message, code, details) {
    super(message)
    this.status = status
    this.code = code
    this.details = details
  }
}

function resolveTsFile(spec, fromFile) {
  const base = path.resolve(path.dirname(fromFile), spec)
  for (const candidate of [base, `${base}.ts`, path.join(base, 'index.ts')]) {
    if (fs.existsSync(candidate) && fs.statSync(candidate).isFile()) {
      return candidate
    }
  }
  return null
}

class Harness {
  constructor({ overrides = {}, fetchImpl } = {}) {
    this.overrides = overrides
    this.fetchImpl = fetchImpl ?? (() => Promise.reject(new Error('no fetch')))
    this.messages = []
    this.mounted = []
    this.unmounts = []
    this.unmounted = false
    liveHarnesses.push(this)
    this.moduleCache = new Map()
    this.uuidSeq = 0
    this.window = {}
    this.message = (value) => {
      this.messages.push(value)
    }
    this.message.success = this.message
    this.message.warning = this.message
    this.message.error = this.message
    this.message.info = this.message
  }

  _sandbox(module) {
    const harness = this
    const windowProxy = new Proxy(
      {},
      {
        get: (_, key) => harness.window[key],
        set: (_, key, value) => {
          harness.window[key] = value
          return true
        },
        has: () => true,
      },
    )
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
      fetch: (...args) => harness.fetchImpl(...args),
    }
  }

  _require(spec, fromFile) {
    if (Object.prototype.hasOwnProperty.call(this.overrides, spec)) {
      return this.overrides[spec]
    }
    if (spec === 'vue') {
      return {
        ...vue,
        onMounted: (fn) => this.mounted.push(fn),
        onBeforeUnmount: (fn) => this.unmounts.push(fn),
      }
    }
    if (spec === 'element-plus') {
      return { ElMessage: this.message }
    }
    if (spec === '../ai-inline-progress.vue') {
      if (!this.overrides['__ai-inline-progress']) {
        this.overrides['__ai-inline-progress'] = {
          __esModule: true,
          default: this.loadSfc('ai-inline-progress.vue'),
        }
      }
      return this.overrides['__ai-inline-progress']
    }
    if (spec.endsWith('.vue')) {
      return {}
    }
    const file = resolveTsFile(spec, fromFile)
    if (!file) throw new Error(`cannot resolve "${spec}" from ${fromFile}`)
    if (this.moduleCache.has(file)) return this.moduleCache.get(file)
    const source = fs.readFileSync(file, 'utf8')
    const exportsObject = this._evaluate(source, file)
    this.moduleCache.set(file, exportsObject)
    return exportsObject
  }

  _evaluate(source, filename) {
    const js = ts.transpileModule(source, {
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2022,
        esModuleInterop: true,
      },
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

  loadSfc(relativePath) {
    const file = path.join(d1Dir, relativePath)
    const source = fs.readFileSync(file, 'utf8')
    const { descriptor } = parse(source, { filename: file })
    const compiled = compileScript(descriptor, { id: relativePath }).content
    return this._evaluate(compiled, file).default
  }

  loadSfcDom(relativePath) {
    const file = path.join(d1Dir, relativePath)
    const source = fs.readFileSync(file, 'utf8')
    const { descriptor } = parse(source, { filename: file })
    const compiled = compileScript(descriptor, {
      id: `dom-${relativePath}`,
      inlineTemplate: true,
    }).content
    return this._evaluate(compiled, file).default
  }

  setup(relativePath, props = {}, onEmit) {
    const component = this.loadSfc(relativePath)
    const emitted = []
    const reactiveProps = vue.reactive(props)
    const state = component.setup(reactiveProps, {
      expose() {},
      emit: (...args) => {
        emitted.push(args)
        onEmit?.(...args)
      },
    })
    return { state, emitted, props: reactiveProps }
  }

  runMounted() {
    for (const hook of this.mounted) hook()
  }

  unmount() {
    if (this.unmounted) return
    this.unmounted = true
    for (const hook of this.unmounts) hook()
  }
}

async function settle(times = 5) {
  for (let i = 0; i < times; i += 1) await Promise.resolve()
  await new Promise((resolve) => setTimeout(resolve, 0))
  await vue.nextTick()
}

async function waitUntil(condition, what = 'condition') {
  for (let i = 0; i < 600; i += 1) {
    if (condition()) return
    await new Promise((resolve) => setTimeout(resolve, 1))
  }
  throw new Error(`timed out waiting for ${what}`)
}

/** Bounded condition poll for wall-clock-facing UI (parallel CI can be slow). */
async function waitUntilWithin(condition, what, timeoutMs) {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    if (condition()) return
    await new Promise((resolve) => setTimeout(resolve, 20))
    await vue.nextTick()
  }
  throw new Error(`timed out waiting for ${what}`)
}

function deferred() {
  let resolve, reject
  const promise = new Promise((yes, no) => {
    resolve = yes
    reject = no
  })
  return { promise, resolve, reject }
}

function jsonResponse(status, body) {
  return { ok: status >= 200 && status < 300, status, json: async () => body }
}

function apiError(status, code, message, details) {
  return jsonResponse(status, { error: { code, message, details } })
}

/** Strip the vm-realm prototype so node:assert/strict can compare values. */
function plain(value) {
  return JSON.parse(JSON.stringify(value))
}

function query(url) {
  return new URL(url, 'http://test').searchParams
}

function router(routes) {
  const calls = []
  const impl = async (url, init = {}) => {
    const method = (init.method || 'GET').toUpperCase()
    const pathOnly = String(url).split('?')[0]
    const body = init.body ? JSON.parse(init.body) : undefined
    calls.push({ method, url: String(url), path: pathOnly, body })
    for (const [key, handler] of Object.entries(routes)) {
      const [routeMethod, routePath] = key.split(' ')
      if (routeMethod !== method) continue
      if (routePath.endsWith('*')) {
        if (pathOnly.startsWith(routePath.slice(0, -1))) {
          return typeof handler === 'function' ? handler({ url, path: pathOnly, body }) : handler
        }
      } else if (routePath === pathOnly) {
        return typeof handler === 'function' ? handler({ url, path: pathOnly, body }) : handler
      }
    }
    return apiError(404, 'NOT_FOUND', `no route for ${method} ${pathOnly}`)
  }
  impl.calls = calls
  return impl
}

function callsTo(calls, method, pathPrefix) {
  return calls.filter((call) => call.method === method && call.path.startsWith(pathPrefix))
}

// ---------------------------------------------------------------------------
// Fixtures
// ---------------------------------------------------------------------------

function splitCandidate(overrides = {}) {
  return {
    id: 'cand1',
    plan_id: 'p1',
    task_id: 't1',
    execution_id: 'e1',
    task_type: 'daily_lesson_split',
    contract_version: 1,
    schema_version: 1,
    adoption_state: 'eligible',
    available_targets: ['group_activity'],
    latest_content_version: 3,
    created_at: '2026-10-19T00:00:00Z',
    raw_candidate: {
      group_activity: {
        theme: '主题A',
        objectives: '目标A',
        preparation: '准备A',
        key_points: '重点A',
        difficult_points: '难点A',
        process: '原始过程A',
      },
    },
    source: {
      content_version: 2,
      target_grade: 'middle',
      dependency_hash: 'dep1',
      dependencies: { raw_lesson_plan: '原文' },
      source_excerpt: { raw_lesson_plan: '原文内容' },
    },
    ...overrides,
  }
}

function adaptCandidate(overrides = {}) {
  return {
    id: 'cand1',
    plan_id: 'p1',
    task_id: 't1',
    execution_id: 'e1',
    task_type: 'daily_process_adapt',
    contract_version: 1,
    schema_version: 1,
    adoption_state: 'eligible',
    available_targets: ['group_activity.process'],
    latest_content_version: 3,
    created_at: '2026-10-19T00:00:00Z',
    raw_candidate: { process: '适龄调整后的过程（候选输出）' },
    source: {
      content_version: 2,
      target_grade: 'small',
      dependency_hash: 'dep2',
      dependencies: { baseline_candidate_id: 'b1' },
      // Real backend field is ``process`` (R01), not ``process_source``.
      source_excerpt: { process: '真实输入过程（未调整）', baseline_candidate_id: 'b1' },
    },
    ...overrides,
  }
}

function otherCandidate(overrides = {}) {
  return {
    id: 'cand2',
    plan_id: 'p1',
    task_id: 't2',
    execution_id: 'e2',
    task_type: 'daily_other_activities',
    contract_version: 1,
    schema_version: 1,
    adoption_state: 'eligible',
    available_targets: ['morning_talk', 'afternoon_outdoor'],
    latest_content_version: 3,
    created_at: '2026-10-19T00:00:00Z',
    raw_candidate: {
      morning_talk: { topic: '话题', questions: '问题' },
      afternoon_outdoor: { games: [{ name: '户外游戏' }] },
    },
    source: {
      content_version: 2,
      target_grade: 'middle',
      dependency_hash: 'dep3',
      dependencies: { game_config: {}, calendar_context: {} },
      source_excerpt: { game_config: {}, calendar_context: {}, holiday_context: [] },
    },
    ...overrides,
  }
}

function taskFixture(overrides = {}) {
  return {
    id: 'task1',
    plan_id: 'p1',
    task_type: 'daily_lesson_split',
    status: 'pending',
    reason: null,
    processing_certainty: 'not_sent',
    user_stop_requested: false,
    created_at: '2026-10-19T00:00:00Z',
    updated_at: '2026-10-19T00:00:00Z',
    input_summary: { content_version: 3, target_grade: 'middle', dependency_hash: 'd' },
    execution: null,
    candidate_id: null,
    allowed_actions: ['cancel'],
    retry_requires_ack: false,
    ...overrides,
  }
}

function configFixture(overrides = {}) {
  return {
    ai_config_version: 1,
    protocol_id: 'chat_completions_v1',
    base_url: null,
    model: null,
    has_secret: false,
    configured: false,
    ready: false,
    reason: null,
    ...overrides,
  }
}

function promptFixture(overrides = {}) {
  return {
    task_type: 'daily_lesson_split',
    personal_revision: 1,
    contract_version: 1,
    based_default_revision: 1,
    required_contract_version: 1,
    latest_default_revision: 1,
    guidance: { theme: '默认主题指导', process: '默认过程指导' },
    fields: [
      { key: 'theme', label: '主题指导', default_text: '默认主题指导' },
      { key: 'process', label: '过程指导', default_text: '默认过程指导' },
    ],
    rejected_default_revision: null,
    adaptation_required: false,
    orphaned_guidance: {},
    ...overrides,
  }
}

function modulePromptFixture(taskType, fields) {
  return promptFixture({
    task_type: taskType,
    guidance: Object.fromEntries(fields.map((field) => [field.key, field.default_text])),
    fields,
  })
}

function promptsFixture(overrides = {}) {
  return {
    items: [
      promptFixture(),
      promptFixture({ task_type: 'daily_process_adapt' }),
      promptFixture({ task_type: 'daily_other_activities' }),
    ],
    ...overrides,
  }
}

function classGamesFixture(overrides = {}) {
  return {
    class_id: 'c1',
    class_name: '中一班',
    grade: 'middle',
    config_version: 1,
    game_revision_id: 'gr1',
    revision_no: 1,
    change: { kind: 'class_games', locations: [], game_scope: null, guidance: null },
    ...overrides,
  }
}

function planFixture(overrides = {}) {
  return {
    id: 'p1',
    class_id: 'c1',
    term_id: 't1',
    plan_date: '2026-10-19',
    week_number: 3,
    weekday: 2,
    class_name: '中一班',
    grade: 'middle',
    school_name: '示范幼儿园',
    current_content_version: 3,
    updated_at: 'x',
    content: {
      id: 'cc1',
      version: 3,
      raw_lesson_plan: null,
      split_baseline: null,
      adopted_content: {},
      editor_id: 'u1',
      created_at: 'x',
    },
    ...overrides,
  }
}

function contextFixture() {
  return {
    status: 'ready',
    profile: { id: 'u1', display_name: '王老师' },
    school_name: '示范幼儿园',
    class: { id: 'c1', name: '中一班', grade: 'middle' },
    term: { id: 't1', name: '季节', start_date: '2026-09-01', end_date: '2026-09-30' },
    calendar_revision: { id: 'r1', revision_no: 1 },
    config_version: 1,
    as_of_date: '2026-09-15',
    terms: [],
  }
}

// ---------------------------------------------------------------------------
// ai.ts pure helpers (R01/R02 + calendar warning type)
// ---------------------------------------------------------------------------

async function loadAiHelpers() {
  const harness = new Harness()
  return harness._require('../ai', path.join(d1Dir, 'views', 'X.vue'))
}
async function loadEditorHelpers() {
  const harness = new Harness()
  return harness._require('../editor', path.join(d1Dir, 'views', 'X.vue'))
}

async function testSplitEditFormRoundTrip() {
  const ai = await loadAiHelpers()
  const raw = splitCandidate().raw_candidate
  const edit = ai.splitEditFromRaw(raw)
  assert.deepEqual(plain(edit), {
    theme: '主题A',
    objectives: '目标A',
    preparation: '准备A',
    key_points: '重点A',
    difficult_points: '难点A',
    process: '原始过程A',
  })
  edit.process = '教师改后过程'
  const built = ai.buildSplitCandidate(edit)
  assert.deepEqual(Object.keys(built.group_activity).sort(), [...ai.SPLIT_FIELDS].sort())
  assert.equal(built.group_activity.process, '教师改后过程')
  assert.equal(ai.originalProcess('daily_lesson_split', raw), '原始过程A')
  ok('ai: split edit form round-trips the six fields')
}

async function testOtherEditOmitsEmptyOptionalAndSelectedBoards() {
  const ai = await loadAiHelpers()
  const raw = otherCandidate().raw_candidate
  const form = ai.otherEditFromRaw(raw, ['morning_talk', 'afternoon_outdoor'])
  assert.deepEqual(plain(form.selected), ['morning_talk', 'afternoon_outdoor'])
  const built = ai.buildOtherCandidate(form, ['afternoon_outdoor'])
  assert.deepEqual(Object.keys(built), ['afternoon_outdoor'])
  assert.deepEqual(plain(built.afternoon_outdoor), { games: [{ name: '户外游戏' }] })
  assert.ok(!('area' in built.afternoon_outdoor))
  form.afternoon_outdoor.area = '南操场'
  const built2 = ai.buildOtherCandidate(form, ['afternoon_outdoor'])
  assert.equal(built2.afternoon_outdoor.area, '南操场')
  ok('ai: other-activities editing omits empty optional fields and unselected boards')
}

async function testAdaptSourceUsesRealProcessField() {
  const ai = await loadAiHelpers()
  const candidate = adaptCandidate()
  const excerpt = ai.sourceExcerptText('daily_process_adapt', candidate.source)
  assert.ok(excerpt, 'adapt excerpt present')
  assert.equal(excerpt.value, '真实输入过程（未调整）')
  assert.match(excerpt.label, /真实输入/)
  // A wrong front-end-only field name yields nothing (no fabricated source).
  const wrong = ai.sourceExcerptText('daily_process_adapt', {
    source_excerpt: { process_source: 'x' },
  })
  assert.equal(wrong, null)
  const lines = ai.sourceSummaryLines(candidate.source, 'daily_process_adapt')
  assert.ok(lines.some((line) => line.includes('真实输入过程')))
  ok('ai R01: adapt shows the real source_excerpt.process input, labelled apart from output')
}

async function testOtherSourceConfigPresence() {
  const ai = await loadAiHelpers()
  const empty = ai.sourceSummaryLines(
    { source_excerpt: { game_config: {}, calendar_context: {}, holiday_context: [] } },
    'daily_other_activities',
  )
  assert.ok(empty.some((line) => line.includes('未结合班级游戏配置')))
  const filled = ai.sourceSummaryLines(
    {
      source_excerpt: {
        game_config: { locations: [{ kind: 'area', name: '东操场' }] },
        calendar_context: { effective_state: 'teaching' },
        holiday_context: [{ date: '2026-10-01', name: '国庆节' }],
      },
    },
    'daily_other_activities',
  )
  assert.ok(filled.some((line) => line.includes('已结合当前班级游戏配置')))
  assert.ok(filled.some((line) => line.includes('节假日')))
  ok('ai R02: other-activities source judges the real frozen game-config content')
}

async function testCalendarWarningObjectRendered() {
  const ai = await loadAiHelpers()
  const text = ai.describeCalendarWarning({
    coverage: 'partial',
    unknown_dates: ['2026-10-01'],
    note: '仅表示未知，不推测节日',
  })
  assert.match(text, /覆盖不完整/)
  assert.match(text, /2026-10-01/)
  assert.match(text, /不推测节日/)
  assert.equal(ai.describeCalendarWarning(null), '')
  assert.equal(ai.describeCalendarWarning(undefined), '')
  ok('ai: the object-typed calendar coverage warning renders as text (not [object Object])')
}

async function testClientUnreadable2xxIsIndeterminate() {
  // A truncated / invalid 2xx body must never be returned as null success; the
  // shared client reports it as an indeterminate (status 0) failure.
  const bad = new Harness({
    fetchImpl: async () => ({
      ok: true,
      status: 202,
      json: async () => {
        throw new SyntaxError('unexpected end of JSON input')
      },
    }),
  })
  const client = bad._require('./client', path.join(d1Dir, 'X.ts'))
  await assert.rejects(
    () => client.apiPost('/x', { a: 1 }),
    (err) => err instanceof client.ApiError && err.status === 0,
  )
  const nullBody = new Harness({
    fetchImpl: async () => ({ ok: true, status: 200, json: async () => null }),
  })
  const client2 = nullBody._require('./client', path.join(d1Dir, 'X.ts'))
  await assert.rejects(
    () => client2.apiGet('/x'),
    (err) => err.status === 0,
  )
  // Indeterminate covers 0 and 5xx; a definite 4xx is not indeterminate.
  const ops = bad._require('./operations', path.join(d1Dir, 'X.ts'))
  assert.equal(ops.isIndeterminate(new client.ApiError(0, 'x')), true)
  assert.equal(ops.isIndeterminate(new client.ApiError(503, 'x')), true)
  assert.equal(ops.isIndeterminate(new client.ApiError(409, 'x')), false)
  assert.equal(ops.isIndeterminate(new client.ApiError(422, 'x')), false)
  // A documented pre-commit refusal (executor availability) is definite even
  // at 503; a generic 5xx stays indeterminate.
  assert.equal(
    ops.isIndeterminate(new client.ApiError(503, 'x', 'AI_EXECUTOR_UNAVAILABLE')),
    false,
  )
  assert.equal(
    ops.isIndeterminate(new client.ApiError(503, 'x', 'LOCAL_STORAGE_ERROR')),
    true,
  )
  ok('client: an unreadable/empty 2xx body is indeterminate (never null success)')
}


async function testTrainerFacingLabels() {
  const ai = await loadAiHelpers()
  assert.equal(ai.gradeLabel('middle'), '中班')
  assert.equal(ai.gradeLabel('large'), '大班')
  assert.equal(ai.taskTypeLabel('daily_lesson_split'), '教案拆分')
  assert.equal(ai.taskTypeLabel('daily_process_adapt'), '过程适龄调整')
  // A backend label that is really the key falls back to the Chinese mapping.
  assert.equal(ai.displayFieldLabel({ key: 'process', label: 'process' }), '过程')
  assert.equal(ai.displayFieldLabel({ key: 'theme', label: '' }), '活动主题')
  // Unknown contract fields keep a readable fallback.
  assert.equal(ai.displayFieldLabel({ key: 'weird', label: 'weird' }), 'weird')
  assert.equal(ai.displayFieldLabel({ key: 'weird', label: '自定义说明' }), '自定义说明')
  // The source summary uses the Chinese grade, never the internal enum.
  const lines = ai.sourceSummaryLines(adaptCandidate().source, 'daily_process_adapt')
  assert.ok(lines.some((line) => line.includes('小班')))
  assert.ok(!lines.some((line) => line.includes('small')))
  const headerTimeout = ai.taskReasonLabel('response_header_timeout')
  const incompleteTransfer = ai.taskReasonLabel('incomplete_transfer')
  assert.match(headerTimeout, /响应头/)
  assert.match(headerTimeout, /不会自动重发/)
  assert.match(incompleteTransfer, /传输中断/)
  assert.notEqual(headerTimeout, incompleteTransfer)
  assert.match(ai.taskReasonLabel('malformed_response'), /无法解析/)
  assert.match(ai.taskReasonLabel('wire_framing_invalid'), /分帧/)
  assert.match(ai.taskReasonLabel('reasoning_only'), /推理/)
  assert.match(ai.taskReasonLabel('output_length'), /长度上限/)
  assert.match(ai.taskReasonLabel('candidate_contract_invalid'), /结构校验/)
  assert.equal(ai.taskReasonLabel(null), '')
  ok('ai: trainer-facing labels hide internal task/grade keys with readable fallbacks')
}

async function testComparePreviewAndLabels() {
  const ai = await loadAiHelpers()
  const preview = {
    selected_targets: ['group_activity.process'],
    before: { 'group_activity.process': '旧过程' },
    after: { 'group_activity.process': '新过程' },
  }
  const lines = ai.comparePreview(preview)
  assert.equal(lines[0].changed, true)
  assert.equal(ai.taskStatusLabel('outcome_unknown'), '结果不明（可能已发送）')
  assert.equal(ai.actionLabel('view'), '查看候选')
  assert.equal(ai.candidateOutputLabel('daily_process_adapt'), '调整后的活动过程（候选输出）')
  ok('ai: preview comparison and teacher-facing labels are stable')
}

// ---------------------------------------------------------------------------
// AiTaskPanel (R03/R04/R12)
// ---------------------------------------------------------------------------

function tasksRouter(pages, extras = {}) {
  // pages: array of item arrays; the last page has no cursor.
  return {
    'GET /api/local/ai/tasks': ({ url }) => {
      const cursor = query(url).get('cursor')
      const index = cursor ? Number(cursor.replace('cur', '')) : 0
      const items = pages[index] ?? []
      const next = index + 1 < pages.length ? `cur${index + 1}` : null
      return jsonResponse(200, { items, next_cursor: next })
    },
    'GET /api/local/ai/prompts': () => jsonResponse(200, promptsFixture()),
    ...extras,
  }
}

async function mountTaskPanel({ routes, saveCurrent, props = {}, onEmit }) {
  const fetchImpl = router(routes)
  const harness = new Harness({ fetchImpl })
  const built = harness.setup('views/AiTaskPanel.vue', {
    planId: 'p1',
    planGrade: 'middle',
    contentVersion: 3,
    hasRaw: true,
    hasProcess: true,
    frozen: false,
    saveCurrent,
    pollVisibleMs: 5,
    pollHiddenMs: 5,
    ...props,
  }, onEmit)
  harness.runMounted()
  return { harness, ...built, calls: fetchImpl.calls }
}

// ---------------------------------------------------------------------------
// AiTaskPanel streaming progress DOM harness (default-expanded, collapsible,
// continuous elapsed time, plain text, terminal text not erased)
// ---------------------------------------------------------------------------

function progressFixture(overrides = {}) {
  return {
    available: true,
    task_id: 'task1',
    execution_id: 'exec1',
    attempt_id: 'att1',
    attempt_no: 1,
    seq: 1,
    phase: 'thinking',
    elapsed_ms: 1200,
    last_data_age_ms: 300,
    reasoning: '正在思考的内容',
    content_chars: 12,
    truncated: false,
    ...overrides,
  }
}

function liveTask(overrides = {}) {
  return taskFixture({
    status: 'dispatching',
    execution: {
      id: 'exec1',
      generation: 1,
      ai_config_version: 1,
      personal_revision: 1,
      contract_version: 1,
      default_revision: 1,
      attempt_no: 1,
    },
    allowed_actions: ['cancel'],
    ...overrides,
  })
}

const DomCardStub = {
  setup(_props, { slots, attrs }) {
    return () =>
      vue.h('div', { 'data-d1': attrs['data-d1'] }, [
        slots.header?.(),
        slots.default?.(),
      ])
  },
}

const DomSelectStub = {
  props: { modelValue: [String, Number], disabled: Boolean },
  emits: ['update:modelValue'],
  setup(_props, { slots }) {
    return () => vue.h('div', {}, slots.default?.())
  },
}

const DomOptionStub = {
  props: { label: String, value: [String, Number] },
  setup(props, { slots }) {
    return () =>
      vue.h(
        'option',
        { value: props.value },
        slots.default?.() ?? props.label ?? String(props.value ?? ''),
      )
  },
}

const DomTagStub = {
  setup(_props, { slots, attrs }) {
    return () => vue.h('span', { 'data-d1': attrs['data-d1'] }, slots.default?.())
  },
}

async function mountTaskPanelDom({ routes, props = {} }) {
  const fetchImpl = router(routes)
  const harness = new Harness({ fetchImpl })
  harness.overrides['../ai-inline-progress.vue'] = {
    __esModule: true,
    default: harness.loadSfcDom('ai-inline-progress.vue'),
  }
  const file = path.join(d1Dir, 'views/AiTaskPanel.vue')
  const source = fs.readFileSync(file, 'utf8')
  const { descriptor } = parse(source, { filename: file })
  const compiled = compileScript(descriptor, { id: 'task-dom', inlineTemplate: true }).content
  const component = harness._evaluate(compiled, file).default
  const { root, ops } = createMiniDom()
  const renderer = vue.createRenderer(ops)
  const reactiveProps = vue.reactive({
    planId: 'p1',
    planGrade: 'middle',
    contentVersion: 3,
    hasRaw: true,
    hasProcess: true,
    frozen: false,
    saveCurrent: async () => 'unchanged',
    pollVisibleMs: 5,
    pollHiddenMs: 5,
    onOpenCandidate: () => {},
    onOpenGuidance: () => {},
    onDraftActive: () => {},
    ...props,
  })
  const app = renderer.createApp({
    render: () => vue.h(component, reactiveProps),
  })
  app.component('el-card', DomCardStub)
  app.component('el-button', DomButtonStub)
  app.component('el-select', DomSelectStub)
  app.component('el-option', DomOptionStub)
  app.component('el-tag', DomTagStub)
  app.component('el-alert', DomAlertStub)
  app.mount(root)
  harness.runMounted()
  await settle()
  return { harness, root, ops, app, calls: fetchImpl.calls, props: reactiveProps }
}

async function testTaskProgressVisibleCollapsibleAndKeptAfterTerminal() {
  let live = true
  let progressCalls = 0
  const routes = {
    'GET /api/local/ai/tasks': () =>
      jsonResponse(200, {
        items: [
          live
            ? liveTask()
            : taskFixture({
                status: 'succeeded',
                execution: liveTask().execution,
                candidate_id: 'cand1',
                allowed_actions: [],
              }),
        ],
        next_cursor: null,
      }),
    'GET /api/local/ai/tasks/task1/progress': () => {
      progressCalls += 1
      return jsonResponse(
        200,
        progressFixture({ reasoning: '<img src=x onerror=alert(1)>思考中' }),
      )
    },
    'GET /api/local/ai/prompts': () => jsonResponse(200, promptsFixture()),
  }
  const { root, calls, harness } = await mountTaskPanelDom({ routes })
  await waitUntil(
    () => byD1(root, 'ai-inline-task1') !== null,
    'inline progress card',
  )
  assert.ok(byD1(root, 'ai-progress-task1'), 'progress block is visible while live')
  assert.match(nodeText(byD1(root, 'ai-progress-task1')), /正在思考/)
  assert.match(nodeText(byD1(root, 'ai-progress-task1')), /已等待/)
  assert.ok(byD1(root, 'ai-inline-task1'), 'the fixed inline card mirrors the live task')
  await waitUntil(
    () => byD1(root, 'ai-inline-reasoning-text-task1') !== null,
    'inline diagnostic text',
  )
  assert.match(
    nodeText(byD1(root, 'ai-inline-reasoning-text-task1')),
    /<img src=x onerror=alert\(1\)>思考中/,
    'provider reasoning is shown as escaped plain text in the inline card',
  )
  assert.ok(
    byD1(root, 'ai-progress-text-task1'),
    'the task history shows the read-only provider diagnostic text',
  )
  assert.match(
    nodeText(byD1(root, 'ai-progress-text-task1')),
    /<img src=x onerror=alert\(1\)>思考中/,
    'the diagnostic text is the provider text, escaped as plain text',
  )
  assert.equal(
    walkElements(root).filter((node) => node.tag === 'img').length,
    0,
    'no reasoning is rendered as HTML',
  )
  assert.ok(progressCalls > 0, 'progress is polled read-only')

  live = false
  await waitUntil(
    () => nodeText(byD1(root, 'ai-progress-task1')).includes('已收到结果'),
    'terminal progress phase',
  )
  assert.ok(
    byD1(root, 'ai-progress-task1'),
    'a terminal refresh must not erase text the teacher already saw',
  )
  assert.doesNotMatch(
    nodeText(byD1(root, 'ai-progress-task1')),
    /正在思考/,
    'a persisted terminal task must not keep the thinking phase',
  )
  assert.match(
    nodeText(byD1(root, 'ai-progress-text-task1')),
    /思考中/,
    'in-memory diagnostic text stays readable after the terminal refresh',
  )
  const frozen = nodeText(byD1(root, 'ai-progress-task1'))
  harness.window.__d1AiTasks.progressTick()
  await settle()
  assert.equal(
    nodeText(byD1(root, 'ai-progress-task1')),
    frozen,
    'terminal elapsed is fixed, not accumulated on later renders',
  )
  assert.equal(
    callsTo(calls, 'POST', '/api/local/ai/tasks').length,
    0,
    'reading progress never creates a new task/provider request',
  )
  ok('tasks streaming: progress is immediate, escaped and kept after terminal without another request')
}

async function testExternalReflectionUsesSharedProgressWithoutAnotherSubmit() {
  let accepted = false
  let done = false
  const updates = []
  const reflectionSlot = createMiniDom().root
  const reflection = () => liveTask({
    task_type: 'daily_reflection_generate',
    status: done ? 'succeeded' : 'dispatching',
    candidate_id: done ? 'reflection-candidate' : null,
  })
  const { root, harness, calls } = await mountTaskPanelDom({
    props: {
      reflectionProgressTarget: reflectionSlot,
      onReflectionUpdated: (task) => updates.push(task),
    },
    routes: {
      'GET /api/local/ai/tasks': () => jsonResponse(200, { items: accepted ? [reflection()] : [], next_cursor: null }),
      'GET /api/local/ai/tasks/task1/progress': () => jsonResponse(200, progressFixture({ reasoning: '反思思考内容' })),
      'GET /api/local/ai/prompts': () => jsonResponse(200, promptsFixture()),
    },
  })
  assert.equal(harness.window.__d1AiTasks.liveCount(), 0)
  assert.equal(harness.window.__d1AiTasks.observeReflectionTask({ ...reflection(), plan_id: 'other-plan' }), false)
  accepted = true
  assert.equal(harness.window.__d1AiTasks.observeReflectionTask({ ...reflection(), status: 'pending', execution: null }), true)
  await settle()
  assert.ok(byD1(reflectionSlot, 'ai-progress-task1'), 'accepted task is immediately shown at the reflection section')
  assert.equal(byD1(root, 'ai-progress-task1'), null, 'one progress owner, no duplicated history rendering')
  await waitUntil(() => nodeText(byD1(reflectionSlot, 'ai-progress-task1')).includes('正在'), 'reflection phase')
  assert.match(
    nodeText(byD1(reflectionSlot, 'ai-progress-text-task1')),
    /反思思考内容/,
    'reflection diagnostics are read-only in the shared task history block',
  )
  done = true
  await waitUntil(() => updates.some((task) => task.status === 'succeeded'), 'reflection completion update')
  assert.equal(updates.at(-1).candidate_id, 'reflection-candidate')
  assert.equal(byD1Button(reflectionSlot, 'ai-view-task1'), null, 'normal reflection completion does not require candidate review')
  assert.match(nodeText(byD1(reflectionSlot, 'ai-progress-task1')), /已收到结果/)
  assert.equal(calls.filter((call) => call.method === 'POST').length, 0, 'progress observation issues no AI/create writes')
  ok('external reflection starts the shared poller and emits completion without another submit; history keeps escaped diagnostics')
}

async function testTaskProgressReadFailureKeepsShownText() {
  let fail = false
  const routes = {
    'GET /api/local/ai/tasks': () =>
      jsonResponse(200, { items: [liveTask()], next_cursor: null }),
    'GET /api/local/ai/tasks/task1/progress': () =>
      fail
        ? apiError(500, 'READ_FAILED', 'progress read failed')
        : jsonResponse(200, progressFixture({ reasoning: '已知的思考文字' })),
    'GET /api/local/ai/prompts': () => jsonResponse(200, promptsFixture()),
  }
  const { root } = await mountTaskPanelDom({ routes })
  await settle()
  assert.match(nodeText(byD1(root, 'ai-progress-task1')), /正在思考/)
  fail = true
  await waitUntil(
    () => byD1(root, 'ai-progress-error-task1') !== null,
    'progress read failure marked',
  )
  assert.match(
    nodeText(byD1(root, 'ai-progress-task1')),
    /正在思考/,
    'a lost progress response keeps the last accepted stage',
  )
  assert.match(
    nodeText(byD1(root, 'ai-progress-text-task1')),
    /已知的思考文字/,
    'a lost progress response keeps the last accepted diagnostic text',
  )
  ok('tasks streaming: a lost progress response never erases the visible stage or last text')
}

async function testTaskProgressExecutionChangeReplacesOldText() {
  let executionId = 'exec1'
  let available = true
  const execution = (id) => ({
    id,
    generation: 1,
    ai_config_version: 1,
    personal_revision: 1,
    contract_version: 1,
    default_revision: 1,
    attempt_no: 1,
  })
  const routes = {
    'GET /api/local/ai/tasks': () =>
      jsonResponse(200, {
        items: [liveTask({ execution: execution(executionId) })],
        next_cursor: null,
      }),
    'GET /api/local/ai/tasks/task1/progress': () =>
      available
        ? jsonResponse(
            200,
            progressFixture({
              execution_id: executionId,
              reasoning: executionId === 'exec1' ? '旧执行思考' : '新执行思考',
            }),
          )
        : jsonResponse(
            200,
            progressFixture({
              available: false,
              execution_id: executionId,
              phase: 'waiting',
              seq: 0,
              reasoning: '',
              elapsed_ms: 0,
              last_data_age_ms: null,
              content_chars: 0,
              truncated: false,
            }),
          ),
    'GET /api/local/ai/prompts': () => jsonResponse(200, promptsFixture()),
  }
  const { harness } = await mountTaskPanel({
    routes,
    saveCurrent: async () => 'unchanged',
  })
  const api = harness.window.__d1AiTasks
  await api.refresh()
  await api.fetchProgress()
  await settle()
  assert.ok(api.progress('task1'))
  assert.match(api.progress('task1').reasoning, /旧执行思考/)

  executionId = 'exec2'
  available = false
  await api.refresh()
  await api.fetchProgress()
  await settle()
  assert.equal(
    api.progress('task1').reasoning,
    '',
    'a new execution must not show the old attempt reasoning',
  )
  assert.equal(api.progress('task1').execution_id, 'exec2')
  assert.equal(api.progress('task1').phase, 'waiting')

  available = true
  await api.refresh()
  await api.fetchProgress()
  await settle()
  assert.match(api.progress('task1').reasoning, /新执行思考/)
  assert.doesNotMatch(api.progress('task1').reasoning, /旧执行思考/)
  ok('tasks streaming: a new execution replaces old progress text')
}

async function testTaskProgressNewAttemptReplacesOldText() {
  let attempt = 1
  let available = true
  const execution = (no) => ({
    id: 'exec1',
    generation: 1,
    ai_config_version: 1,
    personal_revision: 1,
    contract_version: 1,
    default_revision: 1,
    attempt_no: no,
  })
  const routes = {
    'GET /api/local/ai/tasks': () =>
      jsonResponse(200, {
        items: [liveTask({ execution: execution(attempt) })],
        next_cursor: null,
      }),
    'GET /api/local/ai/tasks/task1/progress': () =>
      available
        ? jsonResponse(
            200,
            progressFixture({
              attempt_no: attempt,
              seq: attempt === 1 ? 5 : 1,
              reasoning: attempt === 1 ? '旧尝试思考' : '新尝试思考',
            }),
          )
        : jsonResponse(
            200,
            progressFixture({
              available: false,
              attempt_no: attempt,
              phase: 'waiting',
              seq: 0,
              reasoning: '',
              elapsed_ms: 0,
              last_data_age_ms: null,
              content_chars: 0,
              truncated: false,
            }),
          ),
    'GET /api/local/ai/prompts': () => jsonResponse(200, promptsFixture()),
  }
  const { harness } = await mountTaskPanel({
    routes,
    saveCurrent: async () => 'unchanged',
  })
  const api = harness.window.__d1AiTasks
  await api.refresh()
  await api.fetchProgress()
  await settle()
  assert.match(api.progress('task1').reasoning, /旧尝试思考/)

  attempt = 2
  available = false
  await api.refresh()
  await api.fetchProgress()
  await settle()
  assert.equal(api.progress('task1').attempt_no, 2)
  assert.equal(api.progress('task1').reasoning, '')
  assert.equal(api.progress('task1').phase, 'waiting')

  available = true
  await api.refresh()
  await api.fetchProgress()
  await settle()
  assert.match(api.progress('task1').reasoning, /新尝试思考/)
  assert.doesNotMatch(api.progress('task1').reasoning, /旧尝试思考/)
  ok('tasks streaming: a new attempt resets seq and replaces old text')
}

async function testTaskProgressTerminalFailureStopsThinking() {
  let live = true
  const routes = {
    'GET /api/local/ai/tasks': () =>
      jsonResponse(200, {
        items: [
          live
            ? liveTask()
            : taskFixture({
                status: 'failed',
                reason: 'output_invalid',
                execution: liveTask().execution,
              }),
        ],
        next_cursor: null,
      }),
    'GET /api/local/ai/tasks/task1/progress': () =>
      jsonResponse(200, progressFixture({ reasoning: '失败前的思考' })),
    'GET /api/local/ai/prompts': () => jsonResponse(200, promptsFixture()),
  }
  const { root } = await mountTaskPanelDom({ routes })
  await waitUntil(
    () => nodeText(byD1(root, 'ai-progress-task1')).includes('正在思考'),
    'thinking phase',
  )
  live = false
  await waitUntil(
    () => nodeText(byD1(root, 'ai-progress-task1')).includes('已失败'),
    'failed phase',
  )
  assert.doesNotMatch(nodeText(byD1(root, 'ai-progress-task1')), /正在思考/)
  assert.match(
    nodeText(byD1(root, 'ai-progress-text-task1')),
    /失败前的思考/,
    'a failed terminal task keeps its already-read diagnostic text',
  )
  ok('tasks streaming: a failed terminal task stops the thinking phase but keeps diagnostics')
}

async function testTaskProgressNoSnapshotKeepsStableTimer() {
  const routes = {
    'GET /api/local/ai/tasks': () =>
      jsonResponse(200, {
        items: [liveTask({ status: 'dispatching' })],
        next_cursor: null,
      }),
    'GET /api/local/ai/tasks/task1/progress': () =>
      jsonResponse(
        200,
        progressFixture({
          available: false,
          phase: 'waiting',
          seq: 0,
          reasoning: '',
          elapsed_ms: 0,
          last_data_age_ms: null,
          content_chars: 0,
          truncated: false,
        }),
      ),
    'GET /api/local/ai/prompts': () => jsonResponse(200, promptsFixture()),
  }
  const { root } = await mountTaskPanelDom({ routes })
  await waitUntil(
    () => nodeText(byD1(root, 'ai-progress-task1')).includes('等待服务响应'),
    'waiting feedback',
  )
  await waitUntilWithin(
    () => /已等待 [1-9][0-9]* 秒/.test(nodeText(byD1(root, 'ai-progress-task1'))),
    'positive elapsed timer',
    8000,
  )
  const firstText = nodeText(byD1(root, 'ai-progress-task1'))
  const firstSeconds = Number(/已等待 ([0-9]+) 秒/.exec(firstText)?.[1] ?? 0)
  assert.ok(firstSeconds >= 1, 'the first visible timer value is a real positive second')
  let timerDropped = false
  await waitUntilWithin(
    () => {
      const current = nodeText(byD1(root, 'ai-progress-task1'))
      const seconds = Number(/已等待 ([0-9]+) 秒/.exec(current)?.[1] ?? 0)
      if (seconds === 0) timerDropped = true
      return seconds > firstSeconds
    },
    'elapsed timer grows without being reset by polling',
    8000,
  )
  assert.equal(timerDropped, false, 'the elapsed anchor never drops back to zero')
  const text = nodeText(byD1(root, 'ai-progress-task1'))
  assert.doesNotMatch(text, /NaN/)
  assert.match(text, /已等待 [1-9][0-9]* 秒/)
  ok('tasks streaming: a missing snapshot still has a stable increasing timer')
}

async function testTaskProgressClaimedAndDispatchingLabels() {
  let status = 'claimed'
  const routes = {
    'GET /api/local/ai/tasks': () =>
      jsonResponse(200, {
        items: [liveTask({ status })],
        next_cursor: null,
      }),
    'GET /api/local/ai/tasks/task1/progress': () =>
      jsonResponse(
        200,
        progressFixture({
          available: false,
          phase: 'waiting',
          seq: 0,
          reasoning: '',
          elapsed_ms: 0,
          last_data_age_ms: null,
          content_chars: 0,
          truncated: false,
        }),
      ),
    'GET /api/local/ai/prompts': () => jsonResponse(200, promptsFixture()),
  }
  const { root } = await mountTaskPanelDom({ routes })
  await waitUntil(
    () => nodeText(byD1(root, 'ai-progress-task1')).includes('准备连接供应商'),
    'claimed label',
  )
  status = 'dispatching'
  await waitUntil(
    () => nodeText(byD1(root, 'ai-progress-task1')).includes('等待服务响应'),
    'dispatching label',
  )
  assert.doesNotMatch(nodeText(byD1(root, 'ai-progress-task1')), /正在提交/)
  ok('tasks streaming: pending/claimed/dispatching wording matches the task state')
}

async function testTaskProgressPendingWithoutExecutionHasTimer() {
  let progressCalls = 0
  const routes = {
    'GET /api/local/ai/tasks': () =>
      jsonResponse(200, {
        items: [taskFixture({ status: 'pending', execution: null })],
        next_cursor: null,
      }),
    'GET /api/local/ai/tasks/task1/progress': () => {
      progressCalls += 1
      return jsonResponse(200, progressFixture())
    },
    'GET /api/local/ai/prompts': () => jsonResponse(200, promptsFixture()),
  }
  const { root } = await mountTaskPanelDom({ routes })
  await waitUntil(
    () => nodeText(byD1(root, 'ai-progress-task1')).includes('排队等待处理'),
    'pending waiting feedback',
  )
  await waitUntil(
    () => /已等待 [1-9][0-9]* 秒/.test(nodeText(byD1(root, 'ai-progress-task1'))),
    'positive pending waiting timer',
  )
  assert.match(nodeText(byD1(root, 'ai-progress-task1')), /已等待 [1-9][0-9]* 秒/)
  assert.equal(progressCalls, 0, 'a pending task with no execution starts no progress request')
  ok('tasks streaming: a newly registered pending task has a stable waiting timer')
}

async function testTaskProgressTerminalNeverJumpsBackwards() {
  let live = true
  let failClosing = false
  const routes = {
    'GET /api/local/ai/tasks': () =>
      jsonResponse(200, {
        items: [
          live
            ? liveTask({ status: 'dispatching' })
            : taskFixture({
                status: 'succeeded',
                execution: liveTask().execution,
                candidate_id: 'cand1',
                allowed_actions: [],
              }),
        ],
        next_cursor: null,
      }),
    'GET /api/local/ai/tasks/task1/progress': () =>
      failClosing && !live
        ? apiError(500, 'READ_FAILED', 'closing read failed')
        : jsonResponse(
            200,
            progressFixture({ elapsed_ms: 5000, reasoning: '结束前的思考' }),
          ),
    'GET /api/local/ai/prompts': () => jsonResponse(200, promptsFixture()),
  }
  const { root, harness } = await mountTaskPanelDom({
    routes,
    props: { dialogOpen: true },
  })
  await waitUntil(
    () => nodeText(byD1(root, 'ai-progress-task1')).includes('正在思考'),
    'thinking before terminal',
  )
  await new Promise((resolve) => setTimeout(resolve, 1100))
  await settle()
  const liveText = nodeText(byD1(root, 'ai-progress-task1'))
  const liveSeconds = Number(/已等待 ([0-9]+) 秒/.exec(liveText)?.[1] ?? 0)
  assert.ok(liveSeconds >= 5, liveText)

  live = false
  failClosing = true
  await waitUntil(
    () => nodeText(byD1(root, 'ai-progress-task1')).includes('已收到结果'),
    'terminal phase',
  )
  const terminalText = nodeText(byD1(root, 'ai-progress-task1'))
  const terminalSeconds = Number(/已等待 ([0-9]+) 秒/.exec(terminalText)?.[1] ?? 0)
  assert.ok(
    terminalSeconds >= liveSeconds,
    `terminal elapsed ${terminalSeconds} must not drop below displayed ${liveSeconds}`,
  )
  assert.doesNotMatch(terminalText, /正在思考/)
  harness.window.__d1AiTasks.progressTick()
  await settle()
  assert.equal(nodeText(byD1(root, 'ai-progress-task1')), terminalText)
  assert.match(
    nodeText(byD1(root, 'ai-progress-text-task1')),
    /结束前的思考/,
    'the closing read failure still leaves the last accepted diagnostic text',
  )
  assert.ok(byD1(root, 'ai-progress-error-task1'), 'the failed closing read is marked')
  ok('tasks streaming: terminal elapsed freezes instead of jumping backwards')
}

async function testTaskProgressManualRetryPendingHidesOldTerminal() {
  let status = 'dispatching'
  let executionId = 'exec1'
  let calls = 0
  const execution = (id) => ({
    id,
    generation: 1,
    ai_config_version: 1,
    personal_revision: 1,
    contract_version: 1,
    default_revision: 1,
    attempt_no: 1,
  })
  const routes = {
    'GET /api/local/ai/tasks': () =>
      jsonResponse(200, {
        items: [liveTask({ status, execution: execution(executionId) })],
        next_cursor: null,
      }),
    'GET /api/local/ai/tasks/task1/progress': () => {
      calls += 1
      return jsonResponse(
        200,
        progressFixture({
          execution_id: executionId,
          reasoning: executionId === 'exec1' ? '旧终态思考' : '新尝试思考',
        }),
      )
    },
    'GET /api/local/ai/prompts': () => jsonResponse(200, promptsFixture()),
  }
  const { harness } = await mountTaskPanel({
    routes,
    saveCurrent: async () => 'unchanged',
  })
  const api = harness.window.__d1AiTasks
  await api.refresh()
  await api.fetchProgress()
  await settle()
  assert.match(api.progress('task1').reasoning, /旧终态思考/)

  status = 'failed'
  await api.refresh()
  await api.fetchProgress()
  await settle()
  assert.equal(api.progress('task1').phase, 'failed')

  // Manual retry: pending while the old execution id/attempt is still stored.
  status = 'pending'
  const callsBeforePending = calls
  await api.refresh()
  await api.fetchProgress()
  await settle()
  const pending = api.progress('task1')
  assert.equal(pending.phase, 'waiting')
  assert.equal(pending.reasoning, '')
  assert.equal(pending.execution_id, 'exec1')
  assert.ok(
    Date.now() - pending.receivedAt < 2000,
    'pending wait must start from the retry, not the old attempt',
  )
  assert.equal(
    calls,
    callsBeforePending,
    'a pending task with an old execution must not read old progress',
  )

  // New claim: a new execution and a fresh attempt snapshot replace it.
  status = 'claimed'
  executionId = 'exec2'
  await api.refresh()
  await api.fetchProgress()
  await settle()
  assert.match(api.progress('task1').reasoning, /新尝试思考/)
  assert.doesNotMatch(api.progress('task1').reasoning, /旧终态思考/)
  ok('tasks streaming: manual retry pending hides the old execution progress')
}

async function testTaskProgressLateOldGetDuringPendingDoesNotRestore() {
  let status = 'dispatching'
  let executionId = 'exec1'
  let calls = 0
  let releaseOld
  const oldGate = new Promise((resolve) => {
    releaseOld = resolve
  })
  const execution = (id) => ({
    id,
    generation: 1,
    ai_config_version: 1,
    personal_revision: 1,
    contract_version: 1,
    default_revision: 1,
    attempt_no: 1,
  })
  const routes = {
    'GET /api/local/ai/tasks': () =>
      jsonResponse(200, {
        items: [liveTask({ status, execution: execution(executionId) })],
        next_cursor: null,
      }),
    'GET /api/local/ai/tasks/task1/progress': () => {
      calls += 1
      if (calls === 1) {
        return oldGate.then(() =>
          jsonResponse(
            200,
            progressFixture({ execution_id: 'exec1', reasoning: '迟到的旧思考' }),
          ),
        )
      }
      return jsonResponse(
        200,
        progressFixture({ execution_id: 'exec2', reasoning: '新尝试思考' }),
      )
    },
    'GET /api/local/ai/prompts': () => jsonResponse(200, promptsFixture()),
  }
  const { harness } = await mountTaskPanel({
    routes,
    saveCurrent: async () => 'unchanged',
  })
  const api = harness.window.__d1AiTasks
  await waitUntil(() => calls >= 1, 'old progress request started')
  status = 'pending'
  await api.refresh()
  releaseOld()
  await settle()
  assert.equal(api.progress('task1').phase, 'waiting')
  assert.equal(api.progress('task1').reasoning, '')

  status = 'claimed'
  executionId = 'exec2'
  await api.refresh()
  await api.fetchProgress()
  await settle()
  assert.match(api.progress('task1').reasoning, /新尝试思考/)
  assert.doesNotMatch(api.progress('task1').reasoning, /迟到的旧思考/)
  ok('tasks streaming: a late old GET during pending cannot restore old text')
}

async function testTaskProgressLateOldAttemptResponseCannotOverwriteNew() {  let attempt = 1
  let releaseOld
  const oldGate = new Promise((resolve) => {
    releaseOld = resolve
  })
  let calls = 0
  const routes = {
    'GET /api/local/ai/tasks': () =>
      jsonResponse(200, {
        items: [
          liveTask({
            execution: {
              id: 'exec1',
              generation: 1,
              ai_config_version: 1,
              personal_revision: 1,
              contract_version: 1,
              default_revision: 1,
              attempt_no: attempt,
            },
          }),
        ],
        next_cursor: null,
      }),
    'GET /api/local/ai/tasks/task1/progress': () => {
      calls += 1
      if (calls === 1) {
        return oldGate.then(() =>
          jsonResponse(
            200,
            progressFixture({ attempt_no: 1, seq: 5, reasoning: '旧尝试迟到' }),
          ),
        )
      }
      return jsonResponse(
        200,
        progressFixture({ attempt_no: 2, seq: 1, reasoning: '新尝试文字' }),
      )
    },
    'GET /api/local/ai/prompts': () => jsonResponse(200, promptsFixture()),
  }
  const { harness } = await mountTaskPanel({
    routes,
    saveCurrent: async () => 'unchanged',
  })
  const api = harness.window.__d1AiTasks
  await waitUntil(() => calls >= 1, 'first progress request started')
  attempt = 2
  await api.refresh()
  releaseOld()
  await settle()
  assert.doesNotMatch(
    api.progress('task1')?.reasoning ?? '',
    /旧尝试迟到/,
    'a late old-attempt response must not populate the new attempt cache',
  )
  await api.fetchProgress()
  await settle()
  assert.match(api.progress('task1').reasoning, /新尝试文字/)
  assert.doesNotMatch(api.progress('task1').reasoning, /旧尝试迟到/)
  ok('tasks streaming: a late old-attempt response cannot overwrite new text')
}

async function testTaskProgressWaitingAndGeneratingPhases() {
  let phase = 'waiting'
  const routes = {
    'GET /api/local/ai/tasks': () =>
      jsonResponse(200, { items: [liveTask()], next_cursor: null }),
    'GET /api/local/ai/tasks/task1/progress': () =>
      phase === 'waiting'
        ? jsonResponse(
            200,
            progressFixture({
              available: false,
              phase: 'waiting',
              seq: 0,
              reasoning: '',
              elapsed_ms: 0,
              last_data_age_ms: null,
              content_chars: 0,
              truncated: false,
            }),
          )
        : jsonResponse(
            200,
            progressFixture({ phase: 'generating', reasoning: '', seq: 2 }),
          ),
    'GET /api/local/ai/prompts': () => jsonResponse(200, promptsFixture()),
  }
  const { root } = await mountTaskPanelDom({ routes })
  await waitUntil(
    () => nodeText(byD1(root, 'ai-progress-task1')).includes('等待'),
    'waiting stage',
  )
  phase = 'generating'
  await waitUntil(
    () => nodeText(byD1(root, 'ai-progress-task1')).includes('正在生成结果'),
    'generating stage',
  )
  assert.match(nodeText(byD1(root, 'ai-progress-task1')), /正在生成结果/)
  ok('tasks streaming: waiting and generating stages are labelled')
}

async function testTaskHistoryNoCandidateButtonAndInlineSummary() {
  let live = true
  const opened = []
  const routes = {
    'GET /api/local/ai/tasks': () =>
      jsonResponse(200, {
        items: [
          live
            ? liveTask()
            : taskFixture({
                status: 'succeeded',
                execution: liveTask().execution,
                candidate_id: 'cand1',
                allowed_actions: [],
              }),
        ],
        next_cursor: null,
      }),
    'GET /api/local/ai/tasks/task1/progress': () =>
      jsonResponse(200, progressFixture({ reasoning: '候选生成时的思考' })),
    'GET /api/local/ai/prompts': () => jsonResponse(200, promptsFixture()),
  }
  const { root, harness } = await mountTaskPanelDom({
    routes,
    props: {
      onOpenCandidate: (...args) => opened.push(args),
    },
  })
  await waitUntil(() => byD1(root, 'ai-inline-task1') !== null, 'live inline card')
  live = false
  await harness.window.__d1AiTasks.refresh()
  await waitUntil(
    () => nodeText(byD1(root, 'ai-inline-summary-task1')).includes('候选已生成'),
    'succeeded inline summary',
  )
  assert.equal(byD1Button(root, 'ai-view-task1'), null, 'no candidate button in normal task history')
  assert.equal(
    byD1Button(root, 'ai-inline-action-task1-view-candidate'),
    null,
    'no candidate action in the daily inline status',
  )
  assert.doesNotMatch(nodeText(root), /查看候选/, 'the normal daily task surfaces never ask to review the candidate')
  const summary = nodeText(byD1(root, 'ai-inline-summary-task1'))
  assert.doesNotMatch(summary, /查看候选|点击查看/, 'the success summary no longer sends the teacher to review')
  assert.match(summary, /自动填入/, 'the success summary describes the existing automatic fill')
  const task = harness.window.__d1AiTasks.tasks().find((item) => item.id === 'task1')
  harness.window.__d1AiTasks.viewCandidate(task)
  await settle()
  assert.deepEqual(
    opened.at(-1),
    ['cand1', 'daily_lesson_split', null],
    'the guarded candidate recovery emit API is preserved for contextual routes',
  )
  ok('daily tasks: normal cards and inline status no longer ask to view candidates; emit recovery stays')
}

async function testTerminalSuccessHistoryReadsDiagnosticsOnce() {
  let progressCalls = 0
  const execution = { ...liveTask().execution, attempt_no: 2 }
  const routes = {
    'GET /api/local/ai/tasks': () =>
      jsonResponse(200, {
        items: [
          taskFixture({
            status: 'succeeded',
            execution,
            candidate_id: 'cand1',
            allowed_actions: [],
          }),
        ],
        next_cursor: null,
      }),
    'GET /api/local/ai/tasks/task1/progress': () => {
      progressCalls += 1
      return jsonResponse(
        200,
        progressFixture({
          attempt_no: 2,
          elapsed_ms: 4200,
          reasoning: '完成后第一次打开读到的思考',
        }),
      )
    },
    'GET /api/local/ai/prompts': () => jsonResponse(200, promptsFixture()),
  }
  const { root, harness, props, calls } = await mountTaskPanelDom({
    routes,
    props: { dialogOpen: false },
  })
  await settle(20)
  assert.equal(progressCalls, 0, 'a hidden task/history panel does not read old history')
  props.dialogOpen = true
  await vue.nextTick()
  await waitUntil(
    () => nodeText(byD1(root, 'ai-progress-text-task1')).includes('完成后第一次打开读到的思考'),
    'terminal success diagnostic opened after completion',
  )
  const card = nodeText(byD1(root, 'ai-progress-task1'))
  assert.match(card, /已收到结果/)
  assert.match(card, /第 2 次尝试/)
  assert.match(card, /已等待 4 秒/)
  assert.match(card, /供应商思考过程/)
  assert.match(card, /完成后第一次打开读到的思考/)
  await harness.window.__d1AiTasks.refresh()
  await harness.window.__d1AiTasks.fetchProgress()
  await settle()
  assert.equal(progressCalls, 1, 'terminal diagnostic history is read once, not continuously')
  props.dialogOpen = false
  await vue.nextTick()
  props.dialogOpen = true
  await vue.nextTick()
  await settle(20)
  assert.equal(progressCalls, 1, 'closing and reopening history reuses the loaded in-memory snapshot')
  assert.match(nodeText(byD1(root, 'ai-progress-text-task1')), /完成后第一次打开读到的思考/)
  assert.equal(
    callsTo(calls, 'POST', '/api/local/ai/tasks').length,
    0,
    'reading a terminal diagnostic never creates a task or provider request',
  )
  ok('daily tasks: a completed task opened later shows its in-memory diagnostic text with one read')
}

async function testTerminalFailureHistoryShowsFailureDiagnostics() {
  const routes = {
    'GET /api/local/ai/tasks': () =>
      jsonResponse(200, {
        items: [
          taskFixture({
            status: 'failed',
            reason: 'output_invalid',
            execution: liveTask().execution,
            allowed_actions: ['retry'],
            retry_requires_ack: false,
          }),
        ],
        next_cursor: null,
      }),
    'GET /api/local/ai/tasks/task1/progress': () =>
      jsonResponse(200, progressFixture({ reasoning: '失败前的供应商思考', attempt_no: 1 })),
    'GET /api/local/ai/prompts': () => jsonResponse(200, promptsFixture()),
  }
  const { root } = await mountTaskPanelDom({
    routes,
    props: { dialogOpen: true },
  })
  await waitUntil(
    () => nodeText(byD1(root, 'ai-progress-text-task1')).includes('失败前的供应商思考'),
    'terminal failure diagnostic',
  )
  const card = nodeText(byD1(root, 'ai-progress-task1'))
  assert.match(card, /已失败/)
  assert.match(card, /第 1 次尝试/)
  assert.match(card, /已等待 1 秒/)
  assert.match(nodeText(byD1(root, 'ai-task')), /不符合约定结构/, 'the persisted failure reason remains visible')
  ok('daily tasks: a failed task opened later shows phase, attempt, elapsed, reason and provider text')
}

async function testTerminalDiagnosticEmptyExpiredAndTruncatedStates() {
  const cases = [
    {
      name: 'empty',
      progress: progressFixture({ reasoning: '' }),
      marker: '未返回思考过程',
      text: false,
    },
    {
      name: 'expired',
      progress: progressFixture({
        available: false,
        phase: 'unavailable',
        reasoning: '',
        elapsed_ms: 0,
        last_data_age_ms: null,
        content_chars: 0,
        truncated: false,
      }),
      marker: '缓存已过期',
      text: false,
    },
    {
      name: 'truncated',
      progress: progressFixture({ reasoning: '最近一段可用思考', truncated: true }),
      marker: '最近一段可用思考',
      text: true,
    },
  ]
  for (const item of cases) {
    const routes = {
      'GET /api/local/ai/tasks': () =>
        jsonResponse(200, {
          items: [
            taskFixture({
              status: 'succeeded',
              execution: liveTask().execution,
              candidate_id: 'cand1',
              allowed_actions: [],
            }),
          ],
          next_cursor: null,
        }),
      'GET /api/local/ai/tasks/task1/progress': () => jsonResponse(200, item.progress),
      'GET /api/local/ai/prompts': () => jsonResponse(200, promptsFixture()),
    }
    const { root } = await mountTaskPanelDom({
      routes,
      props: { dialogOpen: true },
    })
    await waitUntil(
      () => {
        const text = byD1(root, 'ai-progress-text-task1')
        const empty = byD1(root, 'ai-progress-empty-task1')
        return nodeText(text).includes(item.marker) || nodeText(empty).includes(item.marker)
      },
      `${item.name} diagnostic state`,
    )
    if (item.text) {
      assert.match(nodeText(byD1(root, 'ai-progress-text-task1')), new RegExp(item.marker))
    } else {
      assert.equal(byD1(root, 'ai-progress-text-task1'), null, `${item.name}: no text is invented`)
      assert.match(nodeText(byD1(root, 'ai-progress-empty-task1')), new RegExp(item.marker))
    }
    if (item.name === 'truncated') {
      assert.match(
        nodeText(byD1(root, 'ai-progress-truncated-task1')),
        /已截断/,
      )
    }
    if (item.name === 'expired') {
      assert.match(nodeText(byD1(root, 'ai-progress-task1')), /耗时未知/)
    }
  }
  ok('daily tasks: empty, expired and truncated provider diagnostics are labelled explicitly')
}

async function testDailyInlineReasoningAbsentAndExpired() {
  let live = true
  const routes = {
    'GET /api/local/ai/tasks': () =>
      jsonResponse(200, {
        items: [
          live
            ? liveTask()
            : taskFixture({
                status: 'succeeded',
                execution: liveTask().execution,
                candidate_id: 'cand1',
                allowed_actions: [],
              }),
        ],
        next_cursor: null,
      }),
    'GET /api/local/ai/tasks/task1/progress': () =>
      jsonResponse(
        200,
        progressFixture({
          available: false,
          phase: 'unavailable',
          reasoning: '',
          elapsed_ms: 0,
          last_data_age_ms: null,
          content_chars: 0,
          truncated: false,
        }),
      ),
    'GET /api/local/ai/prompts': () => jsonResponse(200, promptsFixture()),
  }
  const { root, harness } = await mountTaskPanelDom({
    routes,
    props: { dialogOpen: true },
  })
  await waitUntil(
    () => nodeText(byD1(root, 'ai-inline-reasoning-text-task1')).includes('尚未返回'),
    'inline absent reasoning state',
  )
  assert.equal(byD1(root, 'ai-progress-text-task1'), null, 'absence is not an invented text')
  live = false
  await harness.window.__d1AiTasks.refresh()
  await waitUntil(
    () => nodeText(byD1(root, 'ai-inline-reasoning-text-task1')).includes('缓存已过期'),
    'inline expired reasoning state',
  )
  assert.match(
    nodeText(byD1(root, 'ai-progress-empty-task1')),
    /缓存已过期/,
    'the terminal history also states the cache is expired',
  )
  assert.equal(byD1(root, 'ai-progress-text-task1'), null)
  assert.doesNotMatch(nodeText(root), /重试前的旧思考|别的任务/)
  ok('daily inline: absent and expired snapshots are labelled, never fabricated')
}

async function testTaskRetryClearsStaleDiagnosticText() {
  let status = 'failed'
  const retryBodies = []
  const routes = {
    'GET /api/local/ai/tasks': () =>
      jsonResponse(200, {
        items: [
          status === 'failed'
            ? taskFixture({
                status: 'failed',
                reason: 'output_invalid',
                execution: liveTask().execution,
                allowed_actions: ['retry'],
                retry_requires_ack: false,
              })
            : taskFixture({
                status: 'pending',
                execution: liveTask().execution,
                allowed_actions: ['cancel'],
              }),
        ],
        next_cursor: null,
      }),
    'GET /api/local/ai/tasks/task1/progress': () =>
      jsonResponse(200, progressFixture({ reasoning: '重试前的旧思考' })),
    'POST /api/local/ai/tasks/task1/retry': ({ body }) => {
      retryBodies.push(body)
      status = 'pending'
      return jsonResponse(
        202,
        taskFixture({
          status: 'pending',
          execution: liveTask().execution,
          allowed_actions: ['cancel'],
        }),
      )
    },
    'GET /api/local/ai/prompts': () => jsonResponse(200, promptsFixture()),
  }
  const { root, harness } = await mountTaskPanelDom({
    routes,
    props: { dialogOpen: true },
  })
  await waitUntil(
    () => nodeText(byD1(root, 'ai-progress-text-task1')).includes('重试前的旧思考'),
    'failed diagnostic before retry',
  )
  clickNode(byD1Button(root, 'ai-retry-task1'))
  await waitUntil(
    () => status === 'pending' && nodeText(byD1(root, 'ai-progress-task1')).includes('排队等待处理'),
    'pending after retry',
  )
  assert.equal(retryBodies.length, 1)
  const pending = harness.window.__d1AiTasks.progress('task1')
  assert.equal(pending.phase, 'waiting')
  assert.equal(pending.reasoning, '', 'the explicit retry clears the old attempt diagnostic')
  assert.equal(byD1(root, 'ai-progress-text-task1'), null)
  assert.doesNotMatch(nodeText(byD1(root, 'ai-progress-task1')), /重试前的旧思考/)
  const inlineReasoning = byD1(root, 'ai-inline-reasoning-text-task1')
  assert.ok(inlineReasoning, 'the retried inline card keeps its diagnostic area')
  assert.doesNotMatch(nodeText(inlineReasoning), /重试前的旧思考/, 'the inline card never keeps the old attempt text')
  assert.match(nodeText(inlineReasoning), /供应商尚未返回内容/, 'pending shows a neutral wait state instead of old text')
  ok('daily tasks: an explicit retry clears the previous attempt diagnostic immediately')
}

async function testTaskProgressMismatchedTaskIdIgnored() {
  let progressCalls = 0
  const routes = {
    'GET /api/local/ai/tasks': () =>
      jsonResponse(200, { items: [liveTask()], next_cursor: null }),
    'GET /api/local/ai/tasks/task1/progress': () => {
      progressCalls += 1
      return jsonResponse(
        200,
        progressFixture({ task_id: 'another-task', reasoning: '别的任务思考' }),
      )
    },
    'GET /api/local/ai/prompts': () => jsonResponse(200, promptsFixture()),
  }
  const { root, harness } = await mountTaskPanelDom({ routes })
  await waitUntil(() => progressCalls > 0, 'progress request')
  await settle(20)
  assert.doesNotMatch(
    nodeText(byD1(root, 'ai-progress-task1')),
    /别的任务思考/,
    'a mismatched task id never enters this task diagnostic',
  )
  assert.equal(harness.window.__d1AiTasks.progress('task1').reasoning, '')
  ok('daily tasks: a mismatched task id diagnostic is ignored')
}

async function testTaskTriggerSavesBodyFirstThenRegisters() {
  const order = []
  const routes = tasksRouter([[]], {
    'POST /api/daily-plans/p1/ai-tasks': ({ body }) => {
      order.push('register')
      assert.equal(body.task_type, 'daily_lesson_split')
      assert.equal(body.expected_content_version, 3)
      return jsonResponse(202, taskFixture())
    },
  })
  const { state, calls } = await mountTaskPanel({
    routes,
    saveCurrent: async () => {
      order.push('save')
      return 'unchanged'
    },
  })
  await settle()
  await state.trigger('daily_lesson_split')
  await settle()
  assert.deepEqual(order, ['save', 'register'])
  assert.equal(callsTo(calls, 'POST', '/api/daily-plans/p1/ai-tasks').length, 1)
  ok('tasks: the body is saved before the task is registered')
}

async function testTaskFrozenDuringSaveNeverRegisters() {
  const gate = deferred()
  const routes = tasksRouter([[]], {
    'POST /api/daily-plans/p1/ai-tasks': () => jsonResponse(202, taskFixture()),
  })
  const { state, props, calls } = await mountTaskPanel({
    routes,
    saveCurrent: async () => {
      await gate.promise
      return 'unchanged'
    },
  })
  await settle()
  const pending = state.trigger('daily_lesson_split')
  await settle()
  props.frozen = true
  gate.resolve()
  await pending
  await settle()
  assert.equal(
    callsTo(calls, 'POST', '/api/daily-plans/p1/ai-tasks').length,
    0,
    'a close freeze during the save must not register a task',
  )
  ok('tasks R03: freezing during the save blocks registration')
}

async function testTaskDefiniteExecutorRefusalNotPending() {
  const posts = []
  const routes = tasksRouter([[]], {
    'POST /api/daily-plans/p1/ai-tasks': ({ body }) => {
      posts.push(body)
      return apiError(503, 'AI_EXECUTOR_UNAVAILABLE', '本机 AI 执行器暂不可用；手工功能不受影响')
    },
  })
  const { state } = await mountTaskPanel({ routes, saveCurrent: async () => 'unchanged' })
  await settle()
  await state.trigger('daily_lesson_split')
  await settle()
  assert.equal(posts.length, 1)
  assert.equal(
    state.pendingCreates.value.daily_lesson_split,
    undefined,
    'a definite pre-commit refusal must not create a pending',
  )
  assert.equal(state.panelBusy.value, false)
  assert.match(state.createError.value.daily_lesson_split, /执行器/)
  // Not permanently blocked: a later explicit trigger sends a new request.
  await state.trigger('daily_lesson_split')
  await settle()
  assert.equal(posts.length, 2)
  ok('tasks R08: a definite executor refusal is readable and creates no pending')
}

async function testTaskResubmitDefiniteRefusalKeepsOldPending() {
  const posts = []
  let receiptFound = false
  const routes = tasksRouter([[]], {
    'POST /api/daily-plans/p1/ai-tasks': ({ body }) => {
      posts.push(body)
      if (posts.length === 1) throw new TypeError('network reset')
      return apiError(503, 'AI_EXECUTOR_UNAVAILABLE', '本机 AI 执行器暂不可用；手工功能不受影响')
    },
    'GET /api/local/ai/operations/*': () =>
      receiptFound
        ? jsonResponse(200, {
            request_id: 'r',
            operation_kind: 'ai_task_create',
            result: taskFixture({ id: 'taskOld', status: 'dispatching' }),
            committed_at: 'x',
          })
        : apiError(404, 'AI_OPERATION_NOT_FOUND', '未知'),
  })
  const { state } = await mountTaskPanel({ routes, saveCurrent: async () => 'unchanged' })
  await settle()
  await state.trigger('daily_lesson_split')
  await settle()
  assert.ok(state.pendingCreates.value.daily_lesson_split, 'first lost response is pending')
  const firstKey = state.pendingCreates.value.daily_lesson_split.requestId
  // The same-key resubmit is DEFINITELY refused, but that does not prove the
  // original request did not commit: the pending key/body must be kept.
  await state.resubmitCreate('daily_lesson_split')
  await settle()
  assert.equal(posts.length, 2)
  assert.equal(posts[0].request_id, posts[1].request_id, 'same key kept')
  assert.ok(state.pendingCreates.value.daily_lesson_split, 'the old pending is kept')
  assert.equal(state.pendingCreates.value.daily_lesson_split.requestId, firstKey)
  assert.match(state.createError.value.daily_lesson_split, /待核对/)
  // A later found receipt recovers without a new key.
  receiptFound = true
  await state.queryCreate('daily_lesson_split')
  await settle()
  assert.equal(state.pendingCreates.value.daily_lesson_split, undefined)
  assert.equal(state.tasks.value[0].id, 'taskOld')
  ok('tasks R08: a definite refusal on resubmit keeps the old pending until the receipt resolves')
}

async function testTaskLostCreateKeepsKeyAndQueriesReadOnly() {
  const posts = []
  const routes = tasksRouter([[]], {
    'POST /api/daily-plans/p1/ai-tasks': ({ body }) => {
      posts.push(body)
      throw new TypeError('network reset')
    },
    'GET /api/local/ai/operations/*': () => apiError(404, 'AI_OPERATION_NOT_FOUND', '未知'),
  })
  const { state, calls } = await mountTaskPanel({ routes, saveCurrent: async () => 'unchanged' })
  await settle()
  await state.trigger('daily_lesson_split')
  await settle()
  assert.equal(posts.length, 1)
  assert.ok(state.pendingCreates.value.daily_lesson_split, 'pending create kept')
  // The query button is a read-only GET; it never re-POSTs or swaps the key.
  await state.queryCreate('daily_lesson_split')
  await settle()
  assert.equal(posts.length, 1)
  assert.equal(
    callsTo(calls, 'GET', '/api/local/ai/operations/').length,
    1,
  )
  assert.ok(state.pendingCreates.value.daily_lesson_split)
  ok('tasks R04: a lost create keeps its key and only queries the receipt (read-only)')
}

async function testTaskLostCreateReceiptFoundApplies() {
  const routes = tasksRouter([[]], {
    'POST /api/daily-plans/p1/ai-tasks': () => {
      throw new TypeError('network reset')
    },
    'GET /api/local/ai/operations/*': () =>
      jsonResponse(200, {
        request_id: 'r',
        operation_kind: 'ai_task_create',
        result: taskFixture({ id: 'taskX', status: 'dispatching' }),
        committed_at: 'x',
      }),
  })
  const { state } = await mountTaskPanel({ routes, saveCurrent: async () => 'unchanged' })
  await settle()
  await state.trigger('daily_lesson_split')
  await settle()
  await state.queryCreate('daily_lesson_split')
  await settle()
  assert.equal(state.pendingCreates.value.daily_lesson_split, undefined)
  assert.equal(state.tasks.value[0].id, 'taskX')
  ok('tasks R04: the receipt query resolves a lost create without a new key')
}

async function testTaskPendingCreateBlocksRetriggerAndResubmits() {
  const posts = []
  const routes = tasksRouter([[]], {
    'POST /api/daily-plans/p1/ai-tasks': ({ body }) => {
      posts.push(body)
      if (posts.length === 1) throw new TypeError('network reset')
      return jsonResponse(202, taskFixture({ id: 'taskR' }))
    },
    'GET /api/local/ai/operations/*': () => apiError(404, 'AI_OPERATION_NOT_FOUND', '未知'),
  })
  const { state } = await mountTaskPanel({ routes, saveCurrent: async () => 'unchanged' })
  await settle()
  await state.trigger('daily_lesson_split')
  await settle()
  assert.equal(posts.length, 1)
  assert.ok(state.pendingCreates.value.daily_lesson_split)
  assert.equal(state.panelBusy.value, true)
  // A normal re-trigger must NOT create a new key while the first is unresolved.
  await state.trigger('daily_lesson_split')
  await settle()
  assert.equal(posts.length, 1, 'a pending create blocks a new-key trigger')
  assert.match(state.createError.value.daily_lesson_split, /未决提交/)
  // The explicit same-key/same-body re-submit is the only retry.
  await state.resubmitCreate('daily_lesson_split')
  await settle()
  assert.equal(posts.length, 2)
  assert.equal(posts[0].request_id, posts[1].request_id)
  assert.equal(JSON.stringify(posts[0]), JSON.stringify(posts[1]))
  ok('tasks R04: a pending create blocks re-keying; only an explicit same-key re-submit retries')
}

async function testTaskPendingActionBlocksReentryAndResubmits() {
  const posts = []
  const routes = tasksRouter(
    [[taskFixture({ status: 'claimed' })]],
    {
      'POST /api/local/ai/tasks/task1/cancel': ({ body }) => {
        posts.push(body)
        if (posts.length === 1) throw new TypeError('network reset')
        return jsonResponse(200, taskFixture({ status: 'cancelled', allowed_actions: ['view'] }))
      },
      'GET /api/local/ai/operations/*': () => apiError(404, 'AI_OPERATION_NOT_FOUND', '未知'),
    },
  )
  const { state } = await mountTaskPanel({ routes, saveCurrent: async () => 'unchanged' })
  await settle()
  await state.runAction('task1', 'cancel')
  await settle()
  assert.ok(state.pendingActions.value.task1)
  assert.equal(state.panelBusy.value, true)
  await state.runAction('task1', 'cancel')
  await settle()
  assert.equal(posts.length, 1, 'a pending action blocks re-entry')
  await state.resubmitAction('task1')
  await settle()
  assert.equal(posts.length, 2)
  assert.equal(posts[0].request_id, posts[1].request_id)
  ok('tasks R04: a pending action blocks re-entry; explicit same-key re-submit retries')
}


async function testTaskPanelPaginatesLiveTasks() {
  // The live task is on the second page; a first-page-only read would miss it.
  const routes = tasksRouter([
    [taskFixture({ id: 'old1', status: 'succeeded', candidate_id: 'c-old' })],
    [taskFixture({ id: 'live2', status: 'dispatching' })],
  ])
  const { state } = await mountTaskPanel({ routes, saveCurrent: async () => 'unchanged' })
  await settle()
  await waitUntil(() => state.liveCount.value === 1, 'live task discovered on page 2')
  assert.equal(state.tasks.value.length, 2)
  assert.ok(state.tasks.value.some((task) => task.id === 'live2'))
  ok('tasks R12: the panel pages through the full task list (no truncation)')
}

async function testTaskRetryRequiresExplicitAck() {
  const routes = tasksRouter(
    [
      [
        taskFixture({
          status: 'outcome_unknown',
          processing_certainty: 'unknown',
          allowed_actions: ['retry', 'view'],
          retry_requires_ack: true,
          execution: {
            id: 'exec1',
            generation: 1,
            ai_config_version: 1,
            personal_revision: 1,
            contract_version: 1,
            default_revision: 1,
            attempt_no: 1,
          },
        }),
      ],
    ],
    {
      'POST /api/local/ai/tasks/task1/retry': ({ body }) => {
        assert.equal(body.ack_duplicate_cost, true)
        return jsonResponse(202, taskFixture({ status: 'pending', allowed_actions: ['cancel'] }))
      },
    },
  )
  const { state, calls } = await mountTaskPanel({ routes, saveCurrent: async () => 'unchanged' })
  await settle()
  await state.runAction('task1', 'retry')
  assert.equal(state.ackPending.value, 'task1')
  assert.equal(callsTo(calls, 'POST', '/api/local/ai/tasks/task1/retry').length, 0)
  await state.runAction('task1', 'retry')
  assert.equal(callsTo(calls, 'POST', '/api/local/ai/tasks/task1/retry').length, 1)
  ok('tasks: an unknown-outcome retry needs an explicit duplicate-cost acknowledgement')
}

async function testTaskFailedRetryExecutesOnOneClick() {
  const routes = tasksRouter(
    [[taskFixture({
      status: 'failed',
      reason: 'output_invalid',
      execution: liveTask().execution,
      allowed_actions: ['retry', 'view'],
      retry_requires_ack: false,
    })]],
    {
      'POST /api/local/ai/tasks/task1/retry': ({ body }) => {
        assert.equal(body.ack_duplicate_cost, false)
        return jsonResponse(202, taskFixture({ status: 'pending', allowed_actions: ['cancel'] }))
      },
    },
  )
  const { state, calls } = await mountTaskPanel({ routes, saveCurrent: async () => 'unchanged' })
  await settle()
  state.inlineRecent.value = { task1: true }
  await settle()
  assert.match(state.inlineItems.value[0].summary, /新的请求/)
  await state.runAction('task1', 'retry')
  assert.equal(state.ackPending.value, null)
  assert.equal(callsTo(calls, 'POST', '/api/local/ai/tasks/task1/retry').length, 1)
  ok('tasks: a definite failed retry executes on one click and states it starts a new request')
}

async function testInlineFailedRetryClickExecutesOnce() {
  const posts = []
  let live = true
  const routes = {
    'GET /api/local/ai/tasks': () =>
      jsonResponse(200, {
        items: [live
          ? liveTask()
          : taskFixture({
              status: 'failed',
              reason: 'output_invalid',
              execution: liveTask().execution,
              allowed_actions: ['retry', 'view'],
              retry_requires_ack: false,
            })],
        next_cursor: null,
      }),
    'POST /api/local/ai/tasks/task1/retry': ({ body }) => {
      posts.push(body)
      return jsonResponse(202, taskFixture({
        status: 'pending',
        execution: liveTask().execution,
        allowed_actions: ['cancel'],
      }))
    },
    'GET /api/local/ai/prompts': () => jsonResponse(200, promptsFixture()),
  }
  const { root, harness } = await mountTaskPanelDom({ routes })
  await waitUntil(() => byD1(root, 'ai-inline-task1') !== null, 'live inline card')
  live = false
  await harness.window.__d1AiTasks.refresh()
  await waitUntil(
    () => byD1Button(root, 'ai-inline-action-task1-retry') !== null,
    'inline manual retry button',
  )
  const retryButton = byD1Button(root, 'ai-inline-action-task1-retry')
  assert.ok(retryButton)
  assert.notEqual(retryButton.props.disabled, true)
  retryButton.props.onClick({})
  await settle()
  assert.equal(posts.length, 1, 'one real click posts exactly one retry request')
  assert.equal(posts[0].ack_duplicate_cost, false)
  harness.window.__d1AiTasks.progressTick()
  await settle()
  ok('inline card: a definite failed manual retry click is not a no-op')
}

async function testTaskRefreshFullTraversalNoCap() {
  // A live task on a later page must stay visible across refreshes (no silent
  // 300-item cap, and a later refresh must not shrink the list).
  const pages = []
  for (let i = 0; i < 4; i += 1) {
    pages.push([taskFixture({ id: `old${i}`, status: 'succeeded', candidate_id: `c${i}` })])
  }
  pages[3] = [taskFixture({ id: 'live-late', status: 'dispatching' })]
  const routes = tasksRouter(pages)
  const { state } = await mountTaskPanel({ routes, saveCurrent: async () => 'unchanged' })
  await settle()
  await waitUntil(() => state.liveCount.value === 1, 'live task on page 4')
  assert.ok(state.tasks.value.some((task) => task.id === 'live-late'))
  await state.refresh()
  await settle()
  assert.equal(state.liveCount.value, 1, 'a later refresh keeps the newest live task')
  assert.equal(state.tasks.value.length, 4)
  ok('tasks R12: the panel traverses every page and keeps the newest live task across refreshes')
}

async function testTaskActionLostResponseQueriesOnly() {
  const posts = []
  const routes = tasksRouter(
    [[taskFixture({ status: 'claimed' })]],
    {
      'POST /api/local/ai/tasks/task1/cancel': ({ body }) => {
        posts.push(body)
        throw new TypeError('network reset')
      },
      'GET /api/local/ai/operations/*': () => apiError(404, 'AI_OPERATION_NOT_FOUND', '未知'),
    },
  )
  const { state, calls } = await mountTaskPanel({ routes, saveCurrent: async () => 'unchanged' })
  await settle()
  await state.runAction('task1', 'cancel')
  await settle()
  assert.equal(posts.length, 1)
  assert.ok(state.pendingActions.value.task1, 'pending action kept')
  await state.queryAction('task1')
  await settle()
  assert.equal(posts.length, 1, 'query never re-POSTs')
  assert.equal(callsTo(calls, 'GET', '/api/local/ai/operations/').length, 1)
  ok('tasks R04: a lost cancel keeps its key and only queries the receipt')
}

async function testTaskActionFrozenAndAllowedGuard() {
  const routes = tasksRouter(
    [[taskFixture({ status: 'succeeded', allowed_actions: ['view'] })]],
    {
      'POST /api/local/ai/tasks/task1/cancel': () => jsonResponse(200, taskFixture()),
    },
  )
  const { state, props, calls } = await mountTaskPanel({ routes, saveCurrent: async () => 'unchanged' })
  await settle()
  props.frozen = true
  await state.runAction('task1', 'cancel')
  await settle()
  assert.equal(callsTo(calls, 'POST', '/api/local/ai/tasks/task1/cancel').length, 0)
  ok('tasks: a frozen window or a disallowed action never issues a write')
}

async function testTaskGuidanceStatusAndOpen() {
  const routes = tasksRouter([[]], {
    'GET /api/local/ai/prompts': () =>
      jsonResponse(200, {
        items: [
          promptFixture({ guidance: { theme: '自定义主题', process: '默认过程指导' } }),
          promptFixture({ task_type: 'daily_process_adapt' }),
          promptFixture({ task_type: 'daily_other_activities' }),
        ],
      }),
  })
  const { state, emitted, harness } = await mountTaskPanel({ routes, saveCurrent: async () => 'unchanged' })
  await settle()
  assert.equal(state.guidanceStatus.value.daily_lesson_split, 'custom')
  assert.equal(state.guidanceStatus.value.daily_process_adapt, 'default')
  harness.window.__d1AiTasks.openGuidance('daily_lesson_split')
  assert.deepEqual(emitted.at(-1), ['open-guidance', 'daily_lesson_split'])
  ok('tasks: the AI entry marks default/custom guidance and offers view/edit')
}

async function testAdaptRequiresSavedSplitBaselineAndExplainsRedline() {
  let saves = 0
  const { state, calls } = await mountTaskPanel({
    routes: tasksRouter([[]]),
    props: { hasSplitBaseline: false },
    saveCurrent: async () => { saves += 1; return 'unchanged' },
  })
  await settle()
  await state.trigger('daily_process_adapt')
  assert.equal(saves, 0)
  assert.equal(callsTo(calls, 'POST', '/api/daily-plans/p1/ai-tasks').length, 0)
  assert.match(state.createError.value.daily_process_adapt, /采用并保存教案拆分/)
  const ai = await loadAiHelpers()
  assert.match(ai.TASK_TYPE_HINTS.daily_lesson_split, /拆分完成后自动.*目标年级.*人工审核/)
  assert.match(ai.TASK_TYPE_HINTS.daily_process_adapt, /结果需比较并采用.*Word.*标红/)
  ok('tasks: adaptation requires a saved split baseline and explains when redline appears')
}

async function testTaskCalendarWarningRenderedAsText() {
  const routes = tasksRouter([
    [
      taskFixture({
        input_summary: {
          content_version: 3,
          target_grade: 'middle',
          dependency_hash: 'd',
          calendar_coverage_warning: { coverage: 'partial', unknown_dates: ['2026-10-01'], note: '未知不等于无节日' },
        },
      }),
    ],
  ])
  const { state } = await mountTaskPanel({ routes, saveCurrent: async () => 'unchanged' })
  await settle()
  const ai = await loadAiHelpers()
  const text = ai.describeCalendarWarning(state.tasks.value[0].input_summary.calendar_coverage_warning)
  assert.match(text, /覆盖不完整/)
  assert.ok(!text.includes('[object'))
  ok('tasks: the real object-typed calendar warning is rendered as text')
}

// ---------------------------------------------------------------------------
// CandidatePreview (R06/R07)
// ---------------------------------------------------------------------------

const splitDetail = {
  'GET /api/daily-plans/p1/ai-candidates/cand1': () => jsonResponse(200, splitCandidate()),
}

function previewResponse(body) {
  return jsonResponse(200, {
    preview_token: 'tok-1',
    expires_at: 'x',
    content_version: body.expected_content_version,
    candidate_id: 'cand1',
    selected_targets: body.selected_targets,
    before: {},
    after: {},
    warnings: [],
  })
}

async function mountCandidate({ routes, props = {} }) {
  const fetchImpl = router(routes)
  const harness = new Harness({ fetchImpl })
  const built = harness.setup('views/CandidatePreview.vue', {
    open: true,
    planId: 'p1',
    candidateId: 'cand1',
    contentVersion: 3,
    disabled: false,
    saveBody: async () => 'unchanged',
    captureEpoch: () => 7,
    ...props,
  })
  harness.runMounted()
  return { harness, ...built, calls: fetchImpl.calls }
}

// ---------------------------------------------------------------------------
// CandidatePreview button-level DOM harness (H06-R01)
// ---------------------------------------------------------------------------

function createMiniDom() {
  const make = (type, extra = {}) => ({
    type,
    tag: null,
    text: '',
    props: {},
    children: [],
    parent: null,
    style: { display: '' },
    ...extra,
  })
  const root = make('root')
  const ops = {
    createElement: (tag) => make('element', { tag }),
    createText: (text) => make('text', { text }),
    createComment: (text) => make('comment', { text }),
    setText: (node, text) => {
      node.text = text
    },
    setElementText: (node, text) => {
      node.text = text
      node.children = []
    },
    insert: (child, parent, anchor) => {
      child.parent = parent
      const index = anchor ? parent.children.indexOf(anchor) : -1
      if (index >= 0) parent.children.splice(index, 0, child)
      else parent.children.push(child)
    },
    remove: (child) => {
      const parent = child.parent
      if (!parent) return
      const index = parent.children.indexOf(child)
      if (index >= 0) parent.children.splice(index, 1)
    },
    parentNode: (node) => node.parent,
    nextSibling: (node) => {
      const parent = node.parent
      if (!parent) return null
      const index = parent.children.indexOf(node)
      return parent.children[index + 1] ?? null
    },
    querySelector: () => null,
    setScopeId: () => {},
    cloneNode: (node) => ({
      ...node,
      props: { ...node.props },
      style: { ...(node.style || {}) },
    }),
    insertStaticContent: (content, parent, anchor) => {
      const node = make('element', { tag: 'static', text: content })
      ops.insert(node, parent, anchor)
      return [node, node]
    },
    patchProp: (el, key, _prev, next) => {
      el.props[key] = next
    },
  }
  return { root, ops }
}

const DomButtonStub = {
  props: { disabled: Boolean, loading: Boolean },
  emits: ['click'],
  setup(props, { slots, emit, attrs }) {
    return () =>
      vue.h(
        'button',
        {
          'data-d1': attrs['data-d1'],
          disabled: !!props.disabled,
          onClick: () => {
            if (!props.disabled) emit('click')
          },
        },
        slots.default ? slots.default() : [],
      )
  },
}

const DomDialogStub = {
  props: { modelValue: Boolean, beforeClose: Function, title: String, width: String },
  setup(props, { slots, attrs }) {
    return () =>
      vue.h(
        'div',
        { 'data-d1': attrs['data-d1'], beforeClose: props.beforeClose },
        [slots.default?.(), slots.footer?.()],
      )
  },
}

const DomInputStub = {
  props: {
    modelValue: { default: '' },
    type: String,
    rows: [Number, String],
    disabled: Boolean,
    placeholder: String,
  },
  emits: ['update:modelValue'],
  setup(props, { emit }) {
    return () =>
      vue.h(props.type === 'textarea' ? 'textarea' : 'input', {
        value: props.modelValue ?? '',
        disabled: !!props.disabled,
        placeholder: props.placeholder,
        onInput: (event) => emit('update:modelValue', event.target.value),
      })
  },
}

const DomCheckboxStub = {
  props: { modelValue: Boolean, disabled: Boolean },
  emits: ['update:modelValue'],
  setup(props, { slots, emit, attrs }) {
    return () =>
      vue.h('label', {}, [
        vue.h('input', {
          type: 'checkbox',
          'data-d1': attrs['data-d1'],
          checked: !!props.modelValue,
          disabled: !!props.disabled,
          onChange: (event) => emit('update:modelValue', event.target.checked),
        }),
        slots.default?.(),
      ])
  },
}

const DomAlertStub = {
  props: { title: String, type: String, closable: Boolean },
  setup(_props, { attrs }) {
    return () => vue.h('div', { 'data-d1': attrs['data-d1'] })
  },
}

const DomSpanStub = {
  setup(_props, { attrs }) {
    return () => vue.h('span', { 'data-d1': attrs['data-d1'] })
  },
}

function walkElements(node, out = []) {
  if (node && node.type === 'element') out.push(node)
  for (const child of node?.children ?? []) walkElements(child, out)
  return out
}

function nodeText(node) {
  if (!node) return ''
  if (node.type === 'text') return node.text ?? ''
  return (node.children ?? []).map(nodeText).join('') + (node.text ?? '')
}

function byD1(root, value) {
  return walkElements(root).find((node) => node.props['data-d1'] === value) ?? null
}

function byD1Tag(root, tag, value) {
  return (
    walkElements(root).find(
      (node) => node.tag === tag && node.props['data-d1'] === value,
    ) ?? null
  )
}

function byD1Button(root, value) {
  return byD1Tag(root, 'button', value)
}

function fieldInput(root, label) {
  for (const element of walkElements(root)) {
    if (!(typeof element.props.class === 'string' && element.props.class.includes('field'))) continue
    const labelNode = walkElements(element).find((node) => node.tag === 'label')
    if (nodeText(labelNode).trim() !== label) continue
    const input = walkElements(element).find((node) => ['textarea', 'input'].includes(node.tag))
    if (input) return input
  }
  return null
}

async function processInput(root) {
  let input = fieldInput(root, '过程')
  if (!input) {
    byD1Button(root, 'split-process-edit').props.onClick({})
    await settle()
    input = fieldInput(root, '过程')
  }
  return input
}

function typeInto(node, value) {
  assert.ok(node, 'input/textarea must exist')
  node.props.onInput({ target: { value } })
}

function clickNode(node) {
  assert.ok(node, 'button must exist')
  assert.equal(node.props.disabled, false, 'button must be enabled before clicking')
  node.props.onClick({})
}

async function mountCandidateDom({ routes, props = {} }) {
  const fetchImpl = router(routes)
  const harness = new Harness({ fetchImpl })
  const file = path.join(d1Dir, 'views/CandidatePreview.vue')
  const source = fs.readFileSync(file, 'utf8')
  const { descriptor } = parse(source, { filename: file })
  const compiled = compileScript(descriptor, { id: 'candidate-dom', inlineTemplate: true }).content
  const component = harness._evaluate(compiled, file).default
  const emitted = []
  const { root, ops } = createMiniDom()
  const renderer = vue.createRenderer(ops)
  const app = renderer.createApp({
    render: () =>
      vue.h(component, {
        open: true,
        planId: 'p1',
        candidateId: 'cand1',
        contentVersion: 3,
        disabled: false,
        saveBody: async () => 'unchanged',
        captureEpoch: () => 7,
        'onUpdate:open': (value) => emitted.push(['update:open', value]),
        onAdopted: (result, epoch, origin) => emitted.push(['adopted', result, epoch, origin]),
        onDraftActive: (active) => emitted.push(['draft-active', active]),
        ...props,
      }),
  })
  app.component('el-dialog', DomDialogStub)
  app.component('el-button', DomButtonStub)
  app.component('el-input', DomInputStub)
  app.component('el-checkbox', DomCheckboxStub)
  app.component('el-alert', DomAlertStub)
  app.component('el-tag', DomSpanStub)
  app.component('el-option', DomSpanStub)
  app.component('el-select', DomSpanStub)
  const mountEl = { type: 'element', tag: 'div', text: '', props: {}, children: [], parent: null }
  app.mount(mountEl)
  await settle()
  return { app, mountEl, emitted, fetchImpl }
}

async function testCandidateDomDirtyKeepsCompareAndCancelEnabled() {
  const routes = {
    ...splitDetail,
    'POST /api/daily-plans/p1/ai-candidates/cand1/preview-adoption': ({ body }) => previewResponse(body),
    'POST /api/daily-plans/p1/ai-candidates/cand1/adopt': ({ body }) =>
      jsonResponse(200, {
        changed: true,
        plan_id: 'p1',
        content_id: 'cc2',
        content_version: 4,
        candidate_id: 'cand1',
        selected_targets: ['group_activity'],
        request_id: body.request_id,
      }),
  }
  const { mountEl, emitted, fetchImpl } = await mountCandidateDom({ routes })
  const cancel = byD1Button(mountEl, 'candidate-cancel-edit')
  const preview = byD1Button(mountEl, 'candidate-preview')
  const adopt = byD1Button(mountEl, 'candidate-adopt')
  assert.equal(cancel.props.disabled, false)
  assert.equal(preview.props.disabled, false)
  assert.equal(adopt.props.disabled, false, 'split adoption may internally preview without a separate click')

  typeInto(await processInput(mountEl), '一、导入\n二、观察\n三、比较（教师确认）')
  await settle()
  // This is the H06-R01 defect: a teacher edit must NOT disable compare/cancel.
  assert.equal(cancel.props.disabled, false, 'cancel must stay enabled while dirty')
  assert.equal(preview.props.disabled, false, 'compare must stay enabled while dirty')
  assert.equal(adopt.props.disabled, false, 'split adoption still works without a separate comparison click')

  clickNode(preview)
  await settle()
  assert.equal(callsTo(fetchImpl.calls, 'POST', '/api/daily-plans/p1/ai-candidates/cand1/preview-adoption').length, 1)
  assert.equal(adopt.props.disabled, false, 'adopt is enabled after the viewed comparison')
  clickNode(adopt)
  await settle()
  const adoptCalls = callsTo(fetchImpl.calls, 'POST', '/api/daily-plans/p1/ai-candidates/cand1/adopt')
  assert.equal(adoptCalls.length, 1)
  assert.equal(adoptCalls[0].body.preview_token, 'tok-1')
  assert.ok(emitted.some((event) => event[0] === 'adopted'))
  ok('candidate H06-R01 (Vue template + in-memory renderer, not browser DOM): a real dirty edit keeps compare/cancel enabled and the buttons drive preview+adopt')
}

async function testCandidateDomCancelRestoresWithoutBodyWrite() {
  let previewPosts = 0
  let adoptPosts = 0
  let saveCalls = 0
  const routes = {
    ...splitDetail,
    'POST /api/daily-plans/p1/ai-candidates/cand1/preview-adoption': () => {
      previewPosts += 1
      return jsonResponse(200, {})
    },
    'POST /api/daily-plans/p1/ai-candidates/cand1/adopt': () => {
      adoptPosts += 1
      return jsonResponse(200, {})
    },
  }
  const { mountEl, emitted } = await mountCandidateDom({
    routes,
    props: {
      saveBody: async () => {
        saveCalls += 1
        return 'unchanged'
      },
    },
  })
  const original = splitCandidate().raw_candidate.group_activity.process
  typeInto(await processInput(mountEl), '教师取消前的编辑')
  await settle()
  clickNode(byD1Button(mountEl, 'candidate-cancel-edit'))
  await settle()
  assert.equal(previewPosts, 0)
  assert.equal(adoptPosts, 0)
  assert.equal(saveCalls, 0, 'cancel must not write the body')
  assert.equal(
    (await processInput(mountEl)).props.value,
    original,
    'cancel must restore the original candidate form',
  )
  assert.ok(emitted.some((event) => event[0] === 'update:open' && event[1] === false))
  ok('candidate H06-R01 (Vue template + in-memory renderer): explicit cancel is clickable while dirty, restores the candidate and writes nothing')
}

async function testCandidateDomDirtyStillBlocksDialogClose() {
  const { mountEl } = await mountCandidateDom({ routes: splitDetail })
  typeInto(await processInput(mountEl), '未采用的编辑')
  await settle()
  const dialog = byD1Tag(mountEl, 'div', 'candidate-preview')
  let doneCalls = 0
  dialog.props.beforeClose(() => {
    doneCalls += 1
  })
  assert.equal(doneCalls, 0, 'a dirty candidate must still block leaving')
  ok('candidate H06-R01: dirty still blocks leaving (leave protection unchanged)')
}

async function testCandidateDomAdaptEditCanCompare() {
  const detail = {
    'GET /api/daily-plans/p1/ai-candidates/cand1': () => jsonResponse(200, adaptCandidate()),
  }
  const routes = {
    ...detail,
    'POST /api/daily-plans/p1/ai-candidates/cand1/preview-adoption': ({ body }) => previewResponse(body),
  }
  const { mountEl, fetchImpl } = await mountCandidateDom({ routes })
  typeInto(fieldInput(mountEl, '调整后的活动过程'), '适龄教师编辑后的过程')
  await settle()
  const preview = byD1Button(mountEl, 'candidate-preview')
  assert.equal(preview.props.disabled, false, 'adapt edits must be comparable')
  clickNode(preview)
  await settle()
  assert.equal(callsTo(fetchImpl.calls, 'POST', '/api/daily-plans/p1/ai-candidates/cand1/preview-adoption').length, 1)
  ok('candidate H06-R01 (Vue template + in-memory renderer): an adapt process edit can be compared from the button')
}

async function testCandidateDomOtherEditCanCompare() {
  const detail = {
    'GET /api/daily-plans/p1/ai-candidates/cand1': () =>
      jsonResponse(200, otherCandidate({ id: 'cand1' })),
  }
  const routes = {
    ...detail,
    'POST /api/daily-plans/p1/ai-candidates/cand1/preview-adoption': ({ body }) => previewResponse(body),
  }
  const { mountEl, fetchImpl } = await mountCandidateDom({ routes })
  typeInto(fieldInput(mountEl, '话题'), '教师修改后的话题')
  const board = byD1Tag(mountEl, 'input', 'board-check-morning_talk')
  assert.ok(board, 'the board checkbox must be rendered')
  board.props.onChange({ target: { checked: false } })
  await settle()
  const preview = byD1Button(mountEl, 'candidate-preview')
  assert.equal(preview.props.disabled, false, 'other-activity edits must be comparable')
  clickNode(preview)
  await settle()
  const posts = callsTo(fetchImpl.calls, 'POST', '/api/daily-plans/p1/ai-candidates/cand1/preview-adoption')
  assert.equal(posts.length, 1)
  assert.deepEqual(posts[0].body.selected_targets, ['afternoon_outdoor'])
  ok('candidate H06-R01 (Vue template + in-memory renderer): an other-activity content/board edit can be compared from the button')
}

async function testCandidateDomPreviewInFlightBlocksConflicts() {
  const pending = new Promise(() => {})
  let previewPosts = 0
  const routes = {
    ...splitDetail,
    'POST /api/daily-plans/p1/ai-candidates/cand1/preview-adoption': () => {
      previewPosts += 1
      return pending
    },
  }
  const { mountEl } = await mountCandidateDom({ routes })
  clickNode(byD1Button(mountEl, 'candidate-preview'))
  await settle()
  assert.equal(previewPosts, 1)
  assert.equal(byD1Button(mountEl, 'candidate-cancel-edit').props.disabled, true)
  assert.equal(byD1Button(mountEl, 'candidate-preview').props.disabled, true)
  assert.equal(byD1Button(mountEl, 'candidate-adopt').props.disabled, true)
  // The internal entry points must also refuse to act while a comparison is in
  // flight (belt-and-braces beyond the disabled attribute).
  const processValue = (await processInput(mountEl)).props.value
  byD1Button(mountEl, 'candidate-preview').props.onClick({})
  byD1Button(mountEl, 'candidate-cancel-edit').props.onClick({})
  await settle()
  assert.equal(previewPosts, 1, 'no duplicate comparison while one is in flight')
  assert.equal((await processInput(mountEl)).props.value, processValue, 'cancel must not reset during a comparison')
  ok('candidate H06-R01: an in-flight comparison blocks cancel/adopt and a duplicate compare')
}

async function testCandidateDomInFlightAdoptStillProtected() {
  const pending = new Promise(() => {})
  const routes = {
    ...splitDetail,
    'POST /api/daily-plans/p1/ai-candidates/cand1/preview-adoption': ({ body }) => previewResponse(body),
    'POST /api/daily-plans/p1/ai-candidates/cand1/adopt': () => pending,
  }
  const { mountEl } = await mountCandidateDom({ routes })
  clickNode(byD1Button(mountEl, 'candidate-preview'))
  await settle()
  clickNode(byD1Button(mountEl, 'candidate-adopt'))
  await settle()
  assert.equal(byD1Button(mountEl, 'candidate-cancel-edit').props.disabled, true)
  assert.equal(byD1Button(mountEl, 'candidate-preview').props.disabled, true)
  ok('candidate H06-R01: an in-flight adopt still blocks conflicting operations')
}

async function testCandidateDomUnknownAdoptKeepsPendingGuard() {
  const routes = {
    ...splitDetail,
    'POST /api/daily-plans/p1/ai-candidates/cand1/preview-adoption': ({ body }) => previewResponse(body),
    'POST /api/daily-plans/p1/ai-candidates/cand1/adopt': () => {
      throw new TypeError('network reset')
    },
    'GET /api/local/ai/operations/*': () => apiError(404, 'AI_OPERATION_NOT_FOUND', '未知'),
  }
  const { mountEl } = await mountCandidateDom({ routes })
  clickNode(byD1Button(mountEl, 'candidate-preview'))
  await settle()
  clickNode(byD1Button(mountEl, 'candidate-adopt'))
  await settle()
  assert.equal(byD1Button(mountEl, 'candidate-cancel-edit').props.disabled, true)
  assert.equal(byD1Button(mountEl, 'candidate-preview').props.disabled, true)
  assert.ok(byD1Button(mountEl, 'candidate-adopt-query'), 'receipt query must remain available')
  ok('candidate H06-R01: an unknown adopt keeps the pending guard and receipt query')
}

async function testCandidatePreviewSavesFirstThenAdoptUsesViewedToken() {
  const order = []
  let adoptBody
  let previewCount = 0
  const routes = {
    ...splitDetail,
    'POST /api/daily-plans/p1/ai-candidates/cand1/preview-adoption': ({ body }) => {
      previewCount += 1
      order.push('preview')
      return previewResponse(body)
    },
    'POST /api/daily-plans/p1/ai-candidates/cand1/adopt': ({ body }) => {
      order.push('adopt')
      adoptBody = body
      return jsonResponse(200, {
        changed: true,
        plan_id: 'p1',
        content_id: 'cc2',
        content_version: 4,
        candidate_id: 'cand1',
        selected_targets: ['group_activity'],
        request_id: body.request_id,
      })
    },
  }
  const { state, emitted } = await mountCandidate({
    routes,
    props: {
      saveBody: async () => {
        order.push('save')
        return 'unchanged'
      },
      captureEpoch: () => 7,
    },
  })
  await settle()
  state.splitForm.value.process = '教师改后过程'
  await settle()
  await state.requestPreview()
  await settle()
  assert.deepEqual(order, ['save', 'preview'])
  await state.adopt()
  await settle()
  // The comparison saved the body first; adopt uses the exact viewed token and
  // never auto-refreshes it with a second preview.
  assert.deepEqual(order, ['save', 'preview', 'adopt'])
  assert.equal(previewCount, 1)
  assert.equal(adoptBody.preview_token, 'tok-1')
  assert.equal(adoptBody.expected_content_version, 3)
  const adopted = emitted.find((event) => event[0] === 'adopted')
  assert.equal(adopted[1].content_version, 4)
  assert.equal(adopted[2], 7)
  ok('candidate R06/R10: preview saves first; adopt uses the exactly-viewed token')
}

async function testCandidatePreviewRejectsLateInputAfterSharedSave() {
  let previewPosts = 0
  const { state } = await mountCandidate({
    routes: {
      ...splitDetail,
      'POST /api/daily-plans/p1/ai-candidates/cand1/preview-adoption': () => {
        previewPosts += 1
        return jsonResponse(200, {})
      },
    },
    props: {
      saveBody: async () => 'saved',
      hasUnsavedChanges: () => true,
    },
  })
  await settle()
  await state.requestPreview()
  await settle()
  assert.equal(previewPosts, 0, 'late input after the shared save never reaches the comparison')
  assert.match(state.errorText.value, /未保存输入.*请先保存/)
  ok('candidate current form: late input after the protective save blocks a stale preview')
}

async function testCandidateAdoptFailsWhenPreviewSaveFails() {
  let adoptPosts = 0
  const routes = {
    ...splitDetail,
    'POST /api/daily-plans/p1/ai-candidates/cand1/adopt': () => {
      adoptPosts += 1
      return jsonResponse(200, {})
    },
  }
  const { state } = await mountCandidate({
    routes,
    props: {
      saveBody: async () => 'failed',
      captureEpoch: () => 7,
    },
  })
  await settle()
  await state.requestPreview()
  await settle()
  assert.equal(state.preview.value, null, 'no comparison without a successful body save')
  await state.adopt()
  await settle()
  assert.equal(adoptPosts, 0)
  assert.match(state.errorText.value, /未保存成功|请先预览比较/)
  ok('candidate R10: a failed body save never produces a comparison or an adopt')
}

async function testCandidateFactChangeAfterPreviewRequiresRepreview() {
  const routes = {
    ...splitDetail,
    'POST /api/daily-plans/p1/ai-candidates/cand1/preview-adoption': ({ body }) =>
      previewResponse(body),
    'POST /api/daily-plans/p1/ai-candidates/cand1/adopt': () => {
      throw new Error('must not adopt after a fact change without a new comparison')
    },
  }
  // (a) a body version change after the comparison invalidates it.
  const { state, props } = await mountCandidate({
    routes,
    props: { captureEpoch: () => 7 },
  })
  await settle()
  await state.requestPreview()
  await settle()
  assert.ok(state.preview.value)
  props.contentVersion = 5
  await settle()
  await state.adopt()
  await settle()
  assert.equal(state.preview.value, null)
  assert.match(state.errorText.value, /已变化|请先预览比较/)
  // (b) a body epoch change after the comparison also invalidates it.
  let epoch = 7
  const second = await mountCandidate({ routes, props: { captureEpoch: () => epoch } })
  await settle()
  await second.state.requestPreview()
  await settle()
  epoch = 9
  await second.state.adopt()
  await settle()
  assert.equal(second.state.preview.value, null)
  assert.match(second.state.errorText.value, /已变化|请先预览比较/)
  ok('candidate R06: a body version/epoch change after comparison blocks a stale adopt')
}

async function testCandidateResubmitPendingAdoptSameKey() {
  const adoptBodies = []
  const routes = {
    ...splitDetail,
    'POST /api/daily-plans/p1/ai-candidates/cand1/preview-adoption': ({ body }) =>
      previewResponse(body),
    'POST /api/daily-plans/p1/ai-candidates/cand1/adopt': ({ body }) => {
      adoptBodies.push(body)
      if (adoptBodies.length === 1) throw new TypeError('network reset')
      return jsonResponse(200, {
        changed: true,
        plan_id: 'p1',
        content_id: 'cc2',
        content_version: 4,
        candidate_id: 'cand1',
        selected_targets: ['group_activity'],
        request_id: body.request_id,
      })
    },
    'GET /api/local/ai/operations/*': () => apiError(404, 'AI_OPERATION_NOT_FOUND', '未知'),
  }
  const { state, emitted } = await mountCandidate({ routes })
  await settle()
  await state.requestPreview()
  await settle()
  await state.adopt()
  await settle()
  assert.ok(state.pendingAdopt.value)
  await state.resubmitPendingAdopt()
  await settle()
  assert.equal(adoptBodies.length, 2)
  assert.equal(adoptBodies[0].request_id, adoptBodies[1].request_id)
  assert.equal(adoptBodies[0].preview_token, adoptBodies[1].preview_token)
  assert.ok(emitted.some((event) => event[0] === 'adopted'))
  ok('candidate: an unresolved adopt can be explicitly re-submitted with the same key/body')
}

async function testCandidateStalePreviewNotRestored() {
  const gate = deferred()
  const routes = {
    ...splitDetail,
    'POST /api/daily-plans/p1/ai-candidates/cand1/preview-adoption': async () =>
      gate.promise,
  }
  const { state } = await mountCandidate({ routes })
  await settle()
  state.splitForm.value.process = '第一次编辑'
  await settle()
  const pending = state.requestPreview()
  await settle()
  state.splitForm.value.process = '第二次编辑'
  await settle()
  gate.resolve(previewResponse({ expected_content_version: 3, selected_targets: ['group_activity'] }))
  await pending
  await settle()
  assert.equal(state.preview.value, null, 'a stale preview is never restored (R06)')
  ok('candidate R06: a preview response for an older edit is dropped')
}

async function testCandidateLoadLateResponseIgnored() {
  const gate = deferred()
  const routes = {
    'GET /api/daily-plans/p1/ai-candidates/cand1': async () => gate.promise,
    'GET /api/daily-plans/p1/ai-candidates/cand2': () => jsonResponse(200, otherCandidate()),
  }
  const { state, props } = await mountCandidate({ routes })
  await settle()
  props.candidateId = 'cand2'
  await settle()
  await waitUntil(() => state.candidate.value?.id === 'cand2', 'cand2 loaded')
  gate.resolve(jsonResponse(200, splitCandidate()))
  await settle()
  assert.equal(state.candidate.value.id, 'cand2', 'a late load for the old candidate is ignored')
  ok('candidate R06: a late load response for a switched candidate is ignored')
}

async function testCandidateLostAdoptKeepsOriginalEpoch() {
  let epoch = 3
  let adoptRequestId = null
  const routes = {
    ...splitDetail,
    'POST /api/daily-plans/p1/ai-candidates/cand1/preview-adoption': ({ body }) =>
      previewResponse(body),
    'POST /api/daily-plans/p1/ai-candidates/cand1/adopt': ({ body }) => {
      adoptRequestId = body.request_id
      // The body moves on after the adopt POST was sent.
      epoch = 9
      throw new TypeError('network reset')
    },
    'GET /api/local/ai/operations/*': () =>
      jsonResponse(200, {
        request_id: adoptRequestId,
        operation_kind: 'ai_adopt',
        result: {
          changed: true,
          plan_id: 'p1',
          content_id: 'cc2',
          content_version: 4,
          candidate_id: 'cand1',
          selected_targets: ['group_activity'],
          request_id: adoptRequestId,
        },
        committed_at: 'x',
      }),
  }
  const { state, emitted } = await mountCandidate({
    routes,
    props: { captureEpoch: () => epoch },
  })
  await settle()
  await state.requestPreview()
  await settle()
  await state.adopt()
  await settle()
  const adopted = emitted.find((event) => event[0] === 'adopted')
  assert.ok(adopted)
  assert.equal(adopted[2], 3, 'the original epoch is preserved on recovery (R07)')
  assert.deepEqual(plain(adopted[3]), {
    planId: 'p1', candidateId: 'cand1', taskType: 'daily_lesson_split', targetGrade: 'middle',
  }, 'receipt recovery preserves the original split origin')
  ok('candidate R07: a lost adopt merges the original epoch, never a re-captured one')
}

async function testCandidateLostAdoptUnknownBlocksLeaving() {
  const adoptPosts = []
  const routes = {
    ...splitDetail,
    'POST /api/daily-plans/p1/ai-candidates/cand1/preview-adoption': ({ body }) =>
      previewResponse(body),
    'POST /api/daily-plans/p1/ai-candidates/cand1/adopt': ({ body }) => {
      adoptPosts.push(body)
      throw new TypeError('network reset')
    },
    'GET /api/local/ai/operations/*': () => apiError(404, 'AI_OPERATION_NOT_FOUND', '未知'),
  }
  const { state, emitted } = await mountCandidate({ routes })
  await settle()
  await state.requestPreview()
  await settle()
  await state.adopt()
  await settle()
  assert.ok(state.pendingAdopt.value, 'pending adopt kept')
  assert.equal(state.blocking.value, true)
  let done = 0
  state.beforeClose(() => {
    done += 1
  })
  assert.equal(done, 0, 'an unknown adopt blocks closing')
  state.cancelEdit()
  await settle()
  assert.equal(done, 0)
  state.requestClose()
  assert.equal(
    emitted.filter((event) => event[0] === 'update:open' && event[1] === false).length,
    0,
  )
  // The query button is read-only GET; it never re-POSTs.
  await state.queryPendingAdopt()
  await settle()
  assert.equal(adoptPosts.length, 1)
  assert.match(state.errorText.value, /结果未知/)
  ok('candidate R07: an unknown adopt blocks leaving; query is a read-only GET')
}

async function testCandidateUneditedPreviewCanClose() {
  const routes = {
    ...splitDetail,
    'POST /api/daily-plans/p1/ai-candidates/cand1/preview-adoption': ({ body }) =>
      previewResponse(body),
  }
  const { state, emitted } = await mountCandidate({ routes })
  await settle()
  await state.requestPreview()
  await settle()
  assert.equal(state.preview.value !== null, true)
  assert.equal(state.blocking.value, false)
  state.requestClose()
  assert.ok(emitted.some((event) => event[0] === 'update:open' && event[1] === false))
  ok('candidate: an unedited (non-writing) preview may be closed')
}

async function testCandidateSourceChangedIsReadOnly() {
  const routes = {
    'GET /api/daily-plans/p1/ai-candidates/cand1': () =>
      jsonResponse(200, splitCandidate({ adoption_state: 'source_changed' })),
    'POST /api/daily-plans/p1/ai-candidates/cand1/preview-adoption': () => {
      throw new Error('must not preview a source-changed candidate')
    },
  }
  const { state } = await mountCandidate({ routes })
  await settle()
  assert.equal(state.editable.value, false)
  await state.requestPreview()
  await settle()
  assert.equal(state.preview.value, null)
  ok('candidate: a source-changed candidate is read-only')
}

async function testCandidateAdaptShowsInputSeparately() {
  const routes = {
    'GET /api/daily-plans/p1/ai-candidates/cand1': () => jsonResponse(200, adaptCandidate()),
  }
  const { state } = await mountCandidate({ routes })
  await settle()
  assert.equal(state.taskType.value, 'daily_process_adapt')
  assert.equal(state.adaptForm.value, '适龄调整后的过程（候选输出）')
  // source_excerpt.process is the real input, kept separate from the output.
  const ai = await loadAiHelpers()
  const excerpt = ai.sourceExcerptText('daily_process_adapt', state.candidate.value.source)
  assert.equal(excerpt.value, '真实输入过程（未调整）')
  assert.notEqual(excerpt.value, state.adaptForm.value)
  ok('candidate R01: adapt shows the real input process apart from the candidate output')
}

async function testCandidateTargetChangedKeepsEdit() {
  const routes = {
    ...splitDetail,
    'POST /api/daily-plans/p1/ai-candidates/cand1/preview-adoption': ({ body }) =>
      previewResponse(body),
    'POST /api/daily-plans/p1/ai-candidates/cand1/adopt': () =>
      apiError(409, 'AI_TARGET_CHANGED', '目标已变化'),
  }
  const { state } = await mountCandidate({ routes })
  await settle()
  state.splitForm.value.process = '未采用的编辑'
  await settle()
  await state.requestPreview()
  await settle()
  await state.adopt()
  await settle()
  assert.equal(state.splitForm.value.process, '未采用的编辑')
  assert.match(state.errorText.value, /待替换字段已变化/)
  ok('candidate: a target change keeps the edit and asks for a fresh preview')
}

async function testCandidateVersionConflictReleasesPending() {
  const routes = {
    ...splitDetail,
    'POST /api/daily-plans/p1/ai-candidates/cand1/preview-adoption': ({ body }) =>
      previewResponse(body),
    'POST /api/daily-plans/p1/ai-candidates/cand1/adopt': () =>
      apiError(409, 'VERSION_CONFLICT', '版本冲突'),
  }
  const { state, emitted } = await mountCandidate({ routes })
  await settle()
  state.splitForm.value.process = '保留的编辑'
  await settle()
  await state.requestPreview()
  await settle()
  await state.adopt()
  await settle()
  // A definite 409 means it was NOT committed: the pending request is released,
  // the edit kept, and a fresh comparison is required (not permanently stuck).
  assert.equal(state.pendingAdopt.value, null)
  assert.equal(state.blocking.value, true, 'the kept edit still blocks leaving')
  assert.equal(state.splitForm.value.process, '保留的编辑')
  assert.match(state.errorText.value, /版本已变化|重新预览/)
  state.cancelEdit()
  await settle()
  assert.ok(emitted.some((event) => event[0] === 'update:open' && event[1] === false))
  ok('candidate R07: a definite 409 releases the pending adopt and keeps the edit')
}

async function testOtherBoardsAllShownMissingNotSelectable() {
  const ai = await loadAiHelpers()
  const views = ai.otherBoardViews(['morning_talk'])
  assert.equal(views.length, 4, 'all four boards are shown')
  assert.deepEqual(
    [...views].map((view) => view.board),
    ['morning_games', 'morning_talk', 'post_group_games', 'afternoon_outdoor'],
  )
  assert.equal(views.find((view) => view.board === 'morning_talk').provided, true)
  assert.equal(views.find((view) => view.board === 'morning_games').provided, false)
  // The serialization protocol is unchanged: only provided+selected boards.
  const form = ai.otherEditFromRaw(otherCandidate().raw_candidate, [
    'morning_talk',
    'afternoon_outdoor',
  ])
  const built = ai.buildOtherCandidate(form, ['morning_talk'])
  assert.deepEqual(Object.keys(plain(built)), ['morning_talk'])
  ok('ai §5.3: all four boards are shown; a missing board is unselectable, not omitted')
}

async function testCandidateOtherActivitiesSelectBoards() {
  let previewBody
  const routes = {
    'GET /api/daily-plans/p1/ai-candidates/cand1': () => jsonResponse(200, otherCandidate()),
    'POST /api/daily-plans/p1/ai-candidates/cand1/preview-adoption': ({ body }) => {
      previewBody = body
      return previewResponse(body)
    },
  }
  const { state } = await mountCandidate({ routes })
  await settle()
  assert.deepEqual(plain(state.selected.value), ['morning_talk', 'afternoon_outdoor'])
  state.selected.value = ['morning_talk']
  await settle()
  await state.requestPreview()
  await settle()
  assert.deepEqual(previewBody.selected_targets, ['morning_talk'])
  assert.deepEqual(Object.keys(previewBody.edited_candidate), ['morning_talk'])
  state.selected.value = []
  await settle()
  await state.requestPreview()
  await settle()
  assert.match(state.errorText.value, /至少勾选一个/)
  // A board the candidate never provided cannot be toggled on.
  state.toggleBoard('morning_games', true)
  assert.equal(plain(state.selected.value).includes('morning_games'), false)
  ok('candidate §5.3: a missing board is displayed as 未生成 and cannot be selected')
}

// ---------------------------------------------------------------------------
// AiSettingsPanel (R08)
// ---------------------------------------------------------------------------

function promptPackageFixture(overrides = {}) {
  return {
    configured: true,
    state: 'package',
    active_source: 'package',
    release_sequence: 7,
    published_at: '2026-11-08T00:00:00Z',
    notes: '合成默认指导更新',
    last_checked_at: '2026-11-08T01:00:00Z',
    last_result: 'updated',
    message: '已启用提示词功能包 r7。',
    allowed_tasks: ['daily_lesson_split'],
    package_tasks: [
      {
        task_type: 'daily_lesson_split',
        contract_version: 1,
        default_revision: 3,
      },
    ],
    pending_sequence: null,
    client_version: '0.1.0',
    prompt_sync_error: null,
    ...overrides,
  }
}

function settingsRoutes(extras = {}) {
  return {
    'GET /api/local/ai/config': () => jsonResponse(200, configFixture()),
    'GET /api/local/ai/prompts': () => jsonResponse(200, promptsFixture()),
    'GET /api/local/ai/prompt-package': () =>
      jsonResponse(200, promptPackageFixture()),
    ...extras,
  }
}

async function mountSettings({ routes, props = {} }) {
  const fetchImpl = router(routes)
  const harness = new Harness({ fetchImpl })
  const built = harness.setup('views/AiSettingsPanel.vue', { frozen: false, ...props })
  harness.runMounted()
  return { harness, ...built, calls: fetchImpl.calls }
}

function setGuidanceFor(state, taskType, key, value) {
  const current = state.promptGuides.value[taskType] ?? {}
  state.promptGuides.value = {
    ...state.promptGuides.value,
    [taskType]: { ...current, [key]: value },
  }
}

async function testSettingsSaveConfigNeverProbesSupplier() {
  let patchBody
  const routes = settingsRoutes({
    'PATCH /api/local/ai/config': ({ body }) => {
      patchBody = body
      return jsonResponse(200, configFixture({ ai_config_version: 2, base_url: body.base_url, model: body.model, has_secret: true, configured: true, ready: true }))
    },
  })
  const { state, calls } = await mountSettings({ routes })
  await settle()
  state.configForm.base_url = 'https://api.example.com/v1'
  state.configForm.model = 'my-model'
  state.configForm.secret = 'sk-secret'
  await settle()
  await state.saveConfig()
  await settle()
  assert.equal(patchBody.protocol_id, 'chat_completions_v1')
  assert.equal(patchBody.secret, 'sk-secret')
  for (const call of calls) assert.ok(call.url.startsWith('/api/local/'), `unexpected ${call.url}`)
  assert.match(state.messageText.value, /不会试调用供应商/)
  ok('settings: saving AI config never probes the supplier')
}

async function testSettingsConfigSuccessKeepsNewerInput() {
  const gate = deferred()
  let patchBody
  const routes = settingsRoutes({
    'PATCH /api/local/ai/config': async ({ body }) => {
      patchBody = body
      await gate.promise
      return jsonResponse(200, configFixture({ ai_config_version: 2, base_url: body.base_url, model: body.model, configured: true, has_secret: true, ready: true }))
    },
  })
  const { state } = await mountSettings({ routes })
  await settle()
  state.configForm.base_url = 'https://a/v1'
  state.configForm.model = 'model-1'
  state.configForm.secret = ''
  await settle()
  const pending = state.saveConfig()
  await settle()
  state.configForm.base_url = 'https://a/v1'
  state.configForm.model = 'model-2'
  state.configForm.secret = ''
  await settle()
  gate.resolve()
  await pending
  await settle()
  assert.equal(patchBody.model, 'model-1')
  assert.equal(state.configForm.model, 'model-2', 'a newer model input is preserved (R08)')
  assert.equal(state.configDirty.value, true)
  ok('settings R08: a saved config does not overwrite a newer model input')
}

async function testSettingsSavingOneGuidanceKeepsOtherDrafts() {
  let patchBody
  const routes = settingsRoutes({
    'PATCH /api/local/ai/prompts/daily_lesson_split': ({ body }) => {
      patchBody = body
      return jsonResponse(200, promptFixture({ personal_revision: 2, guidance: { theme: body.guidance.theme, process: body.guidance.process } }))
    },
  })
  const { state } = await mountSettings({ routes })
  await settle()
  setGuidanceFor(state, 'daily_lesson_split', 'theme', '我的拆分指导')
  setGuidanceFor(state, 'daily_process_adapt', 'theme', '尚未保存的适龄指导')
  await settle()
  await state.savePrompt('daily_lesson_split')
  await settle()
  assert.equal(patchBody.guidance.theme, '我的拆分指导')
  // The other task's unsaved draft is untouched.
  assert.equal(
    state.promptGuides.value.daily_process_adapt.theme,
    '尚未保存的适龄指导',
  )
  ok('settings R08: saving one guidance keeps another task\'s unsaved draft')
}

async function testSettingsShowsAndSavesAllPromptModules() {
  const specs = [
    ['daily_reflection_generate', '反思指导', '默认反思指导'],
    ['weekly_games_select', 'instructions', '默认周游戏指导'],
    ['weekly_materials_generate', 'instructions', '默认周材料指导'],
    ['weekly_key_week_focus', 'instructions', ''],
    ['listening_goal_suggest', 'instructions', '默认倾听目标指导'],
    ['game_observation_rewrite', 'instructions', '默认观察改写指导'],
    ['curriculum_review', 'instructions', '默认课程审议指导'],
  ]
  const server = new Map()
  for (const [taskType, key, defaultText] of specs) {
    const fields = [{ key, label: key, default_text: defaultText }]
    if (taskType === 'weekly_key_week_focus') {
      fields.unshift({ key: 'target', label: '目标对象', default_text: 'key_week_focus' })
      fields[1].label = '本地补充指导（仅本机）'
    }
    server.set(taskType, modulePromptFixture(taskType, fields))
  }
  const routes = settingsRoutes({
    'GET /api/local/ai/prompts': () =>
      jsonResponse(200, { items: [...server.values()].map((item) => plain(item)) }),
  })
  for (const [taskType] of specs) {
    routes[`PATCH /api/local/ai/prompts/${taskType}`] = ({ body }) => {
      const previous = server.get(taskType)
      const updated = {
        ...plain(previous),
        personal_revision: previous.personal_revision + 1,
        guidance: plain(body.guidance),
      }
      server.set(taskType, updated)
      return jsonResponse(200, plain(updated))
    }
  }
  const { state, calls } = await mountSettings({ routes })
  await settle()
  assert.ok(calls.some((call) => call.url === '/api/local/ai/prompts?scope=all'))
  assert.deepEqual(
    plain(state.promptGroups.value.map((group) => group.label)),
    ['日计划', '周计划', '一对一倾听', '游戏观察', '课程审议'],
  )
  const weekly = state.promptFor('weekly_key_week_focus')
  assert.ok(weekly)
  const weeklyInstructions = weekly.fields.find((field) => field.key === 'instructions')
  assert.equal(weeklyInstructions?.default_text, '')
  assert.equal(weeklyInstructions?.label, '本地补充指导（仅本机）')
  assert.equal(state.promptGuides.value.weekly_key_week_focus.instructions, '')
  assert.ok(state.promptFor('daily_reflection_generate'))
  for (let index = 0; index < specs.length; index += 1) {
    const [taskType, key] = specs[index]
    const value = `教师保存-${taskType}`
    state.setGuidanceField(taskType, key, value)
    await settle()
    await state.savePrompt(taskType)
    await settle()
    assert.equal(server.get(taskType).guidance[key], value)
  }
  await state.loadPrompts(true)
  await settle()
  for (const [taskType, key] of specs) {
    assert.equal(
      state.promptGuides.value[taskType][key],
      `教师保存-${taskType}`,
      `${taskType} can reopen its saved guidance`,
    )
  }
  ok('settings: all registered modules group and save/reopen through the real prompt UI')
}

async function testSettingsConflictKeepsDraft() {
  const routes = settingsRoutes({
    'PATCH /api/local/ai/prompts/daily_lesson_split': () =>
      apiError(409, 'PROMPT_VERSION_CONFLICT', '版本冲突'),
    'GET /api/local/ai/prompts': () =>
      jsonResponse(200, {
        items: [
          promptFixture({ personal_revision: 5, guidance: { theme: '服务端主题', process: '服务端过程' } }),
          promptFixture({ task_type: 'daily_process_adapt' }),
          promptFixture({ task_type: 'daily_other_activities' }),
        ],
      }),
  })
  const { state } = await mountSettings({ routes })
  await settle()
  setGuidanceFor(state, 'daily_lesson_split', 'theme', '冲突前的草稿')
  await settle()
  await state.savePrompt('daily_lesson_split')
  await settle()
  assert.match(state.errorText.value, /已重新读取/)
  assert.equal(
    state.promptGuides.value.daily_lesson_split.theme,
    '冲突前的草稿',
    'a conflict re-read must not reset the draft (R08)',
  )
  ok('settings R08: a version conflict re-reads but keeps the draft')
}

async function testSettingsRequiredFieldPrefilledFromDefault() {
  const routes = settingsRoutes({
    'GET /api/local/ai/prompts': () =>
      jsonResponse(200, {
        items: [
          promptFixture({
            adaptation_required: true,
            contract_version: 1,
            required_contract_version: 2,
            latest_default_revision: 2,
            guidance: { theme: '旧契约主题' },
            fields: [
              { key: 'theme', label: '主题指导', default_text: '旧契约主题' },
              { key: 'new_field', label: '新字段指导', default_text: '新契约默认文字' },
            ],
            orphaned_guidance: { legacy: '已移除字段' },
          }),
        ],
      }),
  })
  const { state } = await mountSettings({ routes })
  await settle()
  const guide = state.promptGuides.value.daily_lesson_split
  assert.equal(guide.theme, '旧契约主题', 'existing personal text is preserved')
  assert.equal(guide.new_field, '新契约默认文字', 'a new required field is prefilled from the default')
  assert.equal(
    state.prompts.value[0].orphaned_guidance.legacy,
    '已移除字段',
    'orphaned guidance is preserved',
  )
  ok('settings: a new required field is prefilled from the target default')
}

async function testSettingsPromptLostResponseKeepsSameKey() {
  const patchBodies = []
  const routes = settingsRoutes({
    'PATCH /api/local/ai/prompts/daily_lesson_split': ({ body }) => {
      patchBodies.push(body)
      if (patchBodies.length === 1) throw new TypeError('network reset')
      return jsonResponse(200, promptFixture({ personal_revision: 2 }))
    },
    'GET /api/local/ai/operations/*': () => apiError(404, 'AI_OPERATION_NOT_FOUND', '未知'),
    'POST /api/local/ai/prompt-package/check': () =>
      jsonResponse(
        200,
        promptPackageFixture({
          release_sequence: 11,
          last_result: 'updated',
          message: '已启用提示词功能包 r11。',
        }),
      ),
  })
  const { state } = await mountSettings({ routes })
  await settle()
  setGuidanceFor(state, 'daily_lesson_split', 'theme', '改一下')
  await settle()
  await state.savePrompt('daily_lesson_split')
  await settle()
  assert.match(state.errorText.value, /结果未知/)
  const pending = state.pendingWrites.value.find(
    (write) => write.key === 'prompt-daily_lesson_split',
  )
  assert.ok(pending)
  assert.equal(state.draftActive.value, true, 'a pending write counts as a draft')
  await state.checkPromptPackage()
  await settle()
  assert.equal(
    state.pendingWrites.value.find((write) => write.key === 'prompt-daily_lesson_split')
      .body.request_id,
    pending.body.request_id,
    'a package refresh must not replace an unresolved prompt receipt',
  )
  // A normal re-save is refused while the key is unresolved (method-level).
  await state.savePrompt('daily_lesson_split')
  await settle()
  assert.equal(patchBodies.length, 1)
  // Only the explicit same-key/same-body re-submit may retry.
  await state.resubmitWrite('prompt-daily_lesson_split')
  await settle()
  assert.equal(patchBodies.length, 2)
  assert.equal(patchBodies[0].request_id, patchBodies[1].request_id)
  ok('settings R04: an unknown prompt save keeps its key; only an explicit re-submit retries')
}

async function testSettingsAcceptMergesOnlySelectedFields() {
  const routes = settingsRoutes({
    'GET /api/local/ai/prompts/daily_lesson_split/defaults/1/1': () =>
      jsonResponse(200, {
        task_type: 'daily_lesson_split',
        contract_version: 1,
        default_revision: 1,
        guidance: { theme: '默认主题指导', process: '默认过程指导' },
        fields: [
          { key: 'theme', label: '主题指导', default_text: '默认主题指导' },
          { key: 'process', label: '过程指导', default_text: '默认过程指导' },
        ],
        bundle_hash: 'h',
      }),
    'POST /api/local/ai/prompts/daily_lesson_split/accept-default': () =>
      jsonResponse(
        200,
        promptFixture({ personal_revision: 2, guidance: { theme: '默认主题指导', process: '默认过程指导' } }),
      ),
  })
  const { state } = await mountSettings({ routes })
  await settle()
  setGuidanceFor(state, 'daily_lesson_split', 'process', '未保存的过程草稿')
  await settle()
  await state.viewDefault('daily_lesson_split')
  await settle()
  state.toggleAcceptField('daily_lesson_split', 'theme', true)
  await state.acceptDefault('daily_lesson_split')
  await settle()
  const guide = state.promptGuides.value.daily_lesson_split
  assert.equal(guide.theme, '默认主题指导', 'the selected field follows the accepted default')
  assert.equal(guide.process, '未保存的过程草稿', 'an unselected field draft is preserved (R08)')
  ok('settings R08: accept merges only the explicitly selected fields')
}

async function testSettingsRejectKeepsAllGuidance() {
  const routes = settingsRoutes({
    'GET /api/local/ai/prompts/daily_lesson_split/defaults/1/1': () =>
      jsonResponse(200, {
        task_type: 'daily_lesson_split',
        contract_version: 1,
        default_revision: 1,
        guidance: { theme: '默认主题指导', process: '默认过程指导' },
        fields: [
          { key: 'theme', label: '主题指导', default_text: '默认主题指导' },
          { key: 'process', label: '过程指导', default_text: '默认过程指导' },
        ],
        bundle_hash: 'h',
      }),
    'POST /api/local/ai/prompts/daily_lesson_split/reject-default': () =>
      jsonResponse(
        200,
        promptFixture({ personal_revision: 2, rejected_default_revision: 1, guidance: { theme: '默认主题指导', process: '默认过程指导' } }),
      ),
  })
  const { state } = await mountSettings({ routes })
  await settle()
  setGuidanceFor(state, 'daily_lesson_split', 'process', '未保存的过程草稿')
  await settle()
  await state.viewDefault('daily_lesson_split')
  await settle()
  await state.rejectDefault('daily_lesson_split')
  await settle()
  assert.equal(
    state.promptGuides.value.daily_lesson_split.process,
    '未保存的过程草稿',
    'reject changes no guidance field (R08)',
  )
  ok('settings R08: reject changes only the rejected status, keeping all drafts')
}

async function testSettingsSecretNotClearedWhenChangedDuringSave() {
  const gate = deferred()
  const routes = settingsRoutes({
    'PATCH /api/local/ai/config': async () => {
      await gate.promise
      return jsonResponse(200, configFixture({ ai_config_version: 2, base_url: 'https://a/v1', model: 'm', configured: true, has_secret: true, ready: true }))
    },
  })
  const { state } = await mountSettings({ routes })
  await settle()
  state.configForm.base_url = 'https://a/v1'
  state.configForm.model = 'm'
  state.configForm.secret = 'sk-one'
  await settle()
  const pending = state.saveConfig()
  await settle()
  state.configForm.secret = 'sk-two'
  await settle()
  gate.resolve()
  await pending
  await settle()
  assert.equal(state.configForm.secret, 'sk-two', 'a later secret input is not cleared (R08)')
  ok('settings R08: the secret input is cleared only when it is still the submitted value')
}

async function testSettingsInitialLoadGuard() {
  const gate = deferred()
  const routes = settingsRoutes({
    'GET /api/local/ai/config': async () => gate.promise,
  })
  const { state, harness } = await mountSettings({ routes })
  await settle()
  assert.equal(state.configLoaded.value, false)
  // A pre-load input is ignored (fields are disabled until the first read).
  harness.window.__d1AiSettings.setConfigDraft('https://typed/v1', 'typed-model', 'typed-secret')
  assert.equal(state.configForm.model, '', 'pre-load input cannot be captured')
  gate.resolve(jsonResponse(200, configFixture({ base_url: 'https://server/v1', model: 'server-model' })))
  await settle()
  assert.equal(state.configLoaded.value, true)
  assert.equal(state.configForm.model, 'server-model', 'the first read adopts the server state')
  ok('settings R08: a late initial read never overwrites pre-load input (fields are guarded)')
}

async function testSettingsConfigPendingUnknownBlocksAndResubmits() {
  const patchBodies = []
  const routes = settingsRoutes({
    'PATCH /api/local/ai/config': ({ body }) => {
      patchBodies.push(body)
      if (patchBodies.length === 1) throw new TypeError('network reset')
      return jsonResponse(200, configFixture({ ai_config_version: 2, base_url: body.base_url, model: body.model }))
    },
    'GET /api/local/ai/operations/*': () => apiError(404, 'AI_OPERATION_NOT_FOUND', '未知'),
  })
  const { state } = await mountSettings({ routes })
  await settle()
  state.configForm.base_url = 'https://a/v1'
  state.configForm.model = 'm'
  await settle()
  await state.saveConfig()
  await settle()
  assert.ok(state.pendingWrites.value.some((write) => write.key === 'config'))
  assert.equal(state.draftActive.value, true)
  // A normal re-save is refused; only the explicit same-key re-submit retries.
  await state.saveConfig()
  await settle()
  assert.equal(patchBodies.length, 1)
  await state.resubmitWrite('config')
  await settle()
  assert.equal(patchBodies.length, 2)
  assert.equal(patchBodies[0].request_id, patchBodies[1].request_id)
  ok('settings R04: an unresolved config save keeps its key; re-submit is explicit')
}

async function testSettingsFrozenBlocksSave() {
  const routes = settingsRoutes({
    'PATCH /api/local/ai/config': () => jsonResponse(200, configFixture()),
    'POST /api/local/ai/config/clear-secret': () => jsonResponse(200, configFixture()),
  })
  const { state, props, calls } = await mountSettings({ routes })
  await settle()
  state.configForm.base_url = 'https://a/v1'
  state.configForm.model = 'm'
  state.configForm.secret = 'sk'
  props.frozen = true
  await state.saveConfig()
  await state.clearSecret()
  await settle()
  assert.equal(callsTo(calls, 'PATCH', '/api/local/ai/config').length, 0)
  assert.equal(callsTo(calls, 'POST', '/api/local/ai/config/clear-secret').length, 0)
  ok('settings R09: a frozen window blocks all AI setting writes')
}

function initialPackagePromptsFixture() {
  return promptsFixture({
    items: [
      promptFixture({ latest_default_revision: 2 }),
      promptFixture({ task_type: 'daily_process_adapt' }),
      promptFixture({ task_type: 'daily_other_activities' }),
    ],
  })
}

function updatedPromptsFixture() {
  return promptsFixture({
    items: [
      promptFixture({
        latest_default_revision: 3,
        guidance: { theme: '新版主题指导', process: '默认过程指导' },
        fields: [
          { key: 'theme', label: '主题指导', default_text: '新版主题指导' },
          { key: 'process', label: '过程指导', default_text: '默认过程指导' },
        ],
      }),
      promptFixture({ task_type: 'daily_process_adapt' }),
      promptFixture({ task_type: 'daily_other_activities' }),
    ],
  })
}

async function testSettingsPromptPackageStatusAndCheck() {
  let promptReads = 0
  const routes = settingsRoutes({
    'GET /api/local/ai/prompts': () => {
      promptReads += 1
      return jsonResponse(
        200,
        promptReads === 1 ? initialPackagePromptsFixture() : updatedPromptsFixture(),
      )
    },
    'GET /api/local/ai/prompts/daily_lesson_split/defaults/1/2': () =>
      jsonResponse(200, {
        task_type: 'daily_lesson_split',
        contract_version: 1,
        default_revision: 2,
        guidance: { theme: '旧版默认主题', process: '默认过程指导' },
        fields: [
          { key: 'theme', label: '主题指导', default_text: '旧版默认主题' },
          { key: 'process', label: '过程指导', default_text: '默认过程指导' },
        ],
        bundle_hash: 'a'.repeat(64),
      }),
    'POST /api/local/ai/prompt-package/check': () =>
      jsonResponse(
        200,
        promptPackageFixture({
          release_sequence: 8,
          last_result: 'updated',
          message: '已启用提示词功能包 r8。',
          package_tasks: [
            {
              task_type: 'daily_lesson_split',
              contract_version: 1,
              default_revision: 4,
            },
          ],
        }),
      ),
  })
  const { state, calls, emitted } = await mountSettings({ routes })
  await settle()
  assert.equal(state.promptPackage.value.release_sequence, 7)
  assert.equal(state.promptPackage.value.state, 'package')
  assert.equal(state.promptPackageChecking.value, false)
  await state.viewDefault('daily_lesson_split')
  await settle()
  assert.equal(
    state.defaults.value.daily_lesson_split.default_revision,
    2,
  )

  await state.checkPromptPackage()
  await settle()
  assert.equal(state.promptPackage.value.release_sequence, 8)
  assert.equal(state.promptPackage.value.message, '已启用提示词功能包 r8。')
  assert.equal(state.promptPackageChecking.value, false)
  assert.equal(promptReads, 2)
  assert.equal(
    state.prompts.value.find((item) => item.task_type === 'daily_lesson_split')
      .latest_default_revision,
    3,
  )
  assert.equal(
    state.promptGuides.value.daily_lesson_split.theme,
    '新版主题指导',
  )
  assert.equal(
    state.defaults.value.daily_lesson_split.default_revision,
    2,
    'a viewed default keeps its identity after a package refresh',
  )
  assert.equal(callsTo(calls, 'POST', '/api/local/ai/prompt-package/check').length, 1)
  assert.equal(state.draftActive.value, false)
  assert.equal(emitted.at(-1)?.[0] === 'draft-active', true)
  ok('settings: package update refreshes prompts once, preserves viewed default, and does not block manual work')
}

async function testSettingsPromptPackageRefreshPreservesDirtyGuidance() {
  let promptReads = 0
  const routes = settingsRoutes({
    'GET /api/local/ai/prompts': () => {
      promptReads += 1
      return jsonResponse(200, promptReads === 1 ? promptsFixture() : updatedPromptsFixture())
    },
    'POST /api/local/ai/prompt-package/check': () =>
      jsonResponse(
        200,
        promptPackageFixture({
          release_sequence: 11,
          last_result: 'updated',
          message: '已启用提示词功能包 r11。',
        }),
      ),
  })
  const { state } = await mountSettings({ routes })
  await settle()
  setGuidanceFor(state, 'daily_lesson_split', 'theme', '教师未保存的指导')
  await settle()
  assert.equal(state.promptsDirty.value, true)

  await state.checkPromptPackage()
  await settle()
  assert.equal(promptReads, 2)
  assert.equal(
    state.promptGuides.value.daily_lesson_split.theme,
    '教师未保存的指导',
  )
  assert.equal(state.promptsDirty.value, true)
  assert.equal(
    state.prompts.value.find((item) => item.task_type === 'daily_lesson_split')
      .latest_default_revision,
    3,
  )
  ok('settings: package refresh merges new defaults without overwriting unsaved guidance')
}

async function testSettingsPromptPackageRefreshIgnoresLateOlderRead() {
  let promptReads = 0
  const firstRead = deferred()
  const routes = settingsRoutes({
    'GET /api/local/ai/prompts': async () => {
      promptReads += 1
      if (promptReads === 1) {
        await firstRead.promise
        return jsonResponse(200, promptsFixture())
      }
      return jsonResponse(200, updatedPromptsFixture())
    },
    'POST /api/local/ai/prompt-package/check': () =>
      jsonResponse(
        200,
        promptPackageFixture({
          release_sequence: 11,
          last_result: 'updated',
          message: '已启用提示词功能包 r11。',
        }),
      ),
  })
  const { state } = await mountSettings({ routes })
  await settle()
  await state.checkPromptPackage()
  await settle()
  assert.equal(promptReads, 2)
  assert.equal(
    state.prompts.value.find((item) => item.task_type === 'daily_lesson_split')
      .latest_default_revision,
    3,
  )
  firstRead.resolve()
  await settle()
  assert.equal(
    state.prompts.value.find((item) => item.task_type === 'daily_lesson_split')
      .latest_default_revision,
    3,
    'the late older prompt response is ignored',
  )
  assert.equal(
    state.promptGuides.value.daily_lesson_split.theme,
    '新版主题指导',
  )
  ok('settings: a late pre-update prompt read cannot overwrite the package refresh')
}

async function testSettingsPromptPackageCacheFallbackReloadsBuiltin() {
  let promptReads = 0
  const routes = settingsRoutes({
    'GET /api/local/ai/prompts': () => {
      promptReads += 1
      return jsonResponse(200, initialPackagePromptsFixture())
    },
    'POST /api/local/ai/prompt-package/check': () =>
      jsonResponse(
        200,
        promptPackageFixture({
          state: 'cache_invalid',
          active_source: 'builtin',
          release_sequence: 7,
          last_result: 'cache_invalid',
          message: '本地功能包缓存校验失败；当前使用内置或已登记文字。',
        }),
      ),
  })
  const { state } = await mountSettings({ routes })
  await settle()
  await state.checkPromptPackage()
  await settle()
  assert.equal(promptReads, 2)
  assert.equal(state.promptPackage.value.active_source, 'builtin')
  assert.equal(state.promptPackage.value.state, 'cache_invalid')
  assert.equal(
    state.prompts.value.find((item) => item.task_type === 'daily_lesson_split')
      .latest_default_revision,
    2,
  )
  ok('settings: a cache-invalid fallback reloads builtin prompt state')
}

async function testSettingsPromptPackageUnconfiguredAndFailureKeepState() {
  let promptReads = 0
  const routes = settingsRoutes({
    'GET /api/local/ai/prompts': () => {
      promptReads += 1
      return jsonResponse(200, promptsFixture())
    },
    'GET /api/local/ai/prompt-package': () =>
      jsonResponse(
        200,
        promptPackageFixture({
          configured: false,
          state: 'unconfigured',
          active_source: 'builtin',
          release_sequence: null,
          published_at: null,
          notes: null,
          last_result: 'unconfigured',
          message: '提示词包来源未配置；当前使用程序内置文字。',
          package_tasks: [],
        }),
      ),
    'POST /api/local/ai/prompt-package/check': () =>
      apiError(0, 'PACKAGE_OFFLINE', '断网'),
  })
  const { state, calls } = await mountSettings({ routes })
  await settle()
  assert.equal(state.promptPackage.value.configured, false)
  assert.equal(state.promptPackage.value.active_source, 'builtin')
  assert.match(state.promptPackage.value.message, /来源未配置/)

  const before = state.promptPackage.value
  await state.checkPromptPackage()
  await settle()
  assert.equal(state.promptPackage.value, before)
  assert.match(state.errorText.value, /断网/)
  assert.equal(callsTo(calls, 'POST', '/api/local/ai/prompt-package/check').length, 1)
  assert.equal(promptReads, 1, 'unconfigured/failed checks do not reload prompts')
  ok('settings: unconfigured package source stays builtin and a failed check keeps the last status')
}

// ---------------------------------------------------------------------------
// GameConfigPanel (R08/R09)
// ---------------------------------------------------------------------------

async function mountGameConfig({ routes, props = {} }) {
  const fetchImpl = router(routes)
  const harness = new Harness({ fetchImpl })
  const built = harness.setup('views/GameConfigPanel.vue', { frozen: false, ...props })
  harness.runMounted()
  return { harness, ...built, calls: fetchImpl.calls, hook: harness.window.__d1GameConfig }
}

const AiSettingsPanelStub = {
  setup: () => () => null,
}

const UpdatePanelStub = {
  props: {
    open: Boolean,
    status: Object,
    frozen: Boolean,
    operationBusy: Boolean,
    switching: Boolean,
    embedded: Boolean,
  },
  emits: ['update:open', 'check', 'download', 'cancel', 'retry', 'install', 'switch-channel', 'refresh'],
  setup(props, { attrs }) {
    return () =>
      vue.h(
        'section',
        { class: 'kgm-sheet', 'data-d1': attrs['data-d1'] ?? 'update-panel' },
        [
          vue.h('div', { class: 'kgm-sheet-header' }, '应用更新'),
          vue.h('p', {}, props.frozen ? '应用更新已冻结。' : '应用更新检查、下载与安装确认。'),
        ],
      )
  },
}

const FeedbackPanelStub = {
  props: { frozen: Boolean, open: Boolean, submitInRail: Boolean },
  emits: ['draft-active'],
  setup(props, { attrs, expose }) {
    expose({
      focus: () => {},
      submit: async () => {},
      canSubmit: false,
      submitting: false,
    })
    return () =>
      vue.h(
        'div',
        { class: 'feedback-panel', 'data-d1': attrs['data-d1'] ?? 'feedback' },
        [
          vue.h('h3', {}, '问题反馈'),
          vue.h('p', {}, props.frozen ? '问题反馈已冻结。' : '填写反馈内容并核对诊断信息后提交。'),
        ],
      )
  },
}

const AboutLegalNoticesStub = {
  props: { version: String, channel: String },
  setup(props, { attrs }) {
    return () => {
      const installed = props.channel === 'preview'
        ? '幼儿园信息管理系统（预览版）'
        : '幼儿园信息管理系统'
      const version = (props.version ?? '').trim().replace(/^v/i, '')
      const title = version ? `${installed} v${version}` : installed
      return vue.h(
        'div',
        { class: 'about-legal', 'data-d1': attrs['data-d1'] ?? 'settings-legal-notices' },
        [
          vue.h('h3', { class: 'about-title', 'data-d1': 'settings-app-title' }, title),
          vue.h('p', { class: 'about-copyright' }, 'Copyright © 2026 ywyz'),
          vue.h('p', {}, '原创代码和文档采用 MIT 许可证；第三方组件适用各自许可条款。'),
        ],
      )
    }
  },
}

const CollaborationPanelStub = {
  props: { frozen: Boolean, navigationTarget: String, navigationVisible: Boolean },
  emits: ['draft-active'],
  setup(props, { attrs, expose }) {
    expose({
      isDraftActive: () => false,
      draftTargets: () => [],
      currentStatus: () => ({ connected: false }),
      currentPreview: () => null,
      currentPublishPreview: () => null,
      pendingWrite: () => null,
      pendingPromotion: () => null,
      promotionStale: () => false,
      focusDirectory: async () => {},
    })
    return () =>
      vue.h(
        'section',
        { class: 'collaboration', 'data-d1': attrs['data-d1'] ?? 'collaboration' },
        [
          vue.h('h3', {}, '在线协作（独立于本地）'),
          vue.h('p', {}, props.frozen ? '在线协作已冻结。' : '当前未连接在线协作；本地数据独立保存。'),
        ],
      )
  },
}

async function mountSettingsWithGameConfigDom({ routes, context = contextFixture(), reloadContext = () => new Promise(() => {}) }) {
  const fetchImpl = router(routes)
  const harness = new Harness({ fetchImpl })
  const gameFile = path.join(d1Dir, 'views/GameConfigPanel.vue')
  const gameSource = fs.readFileSync(gameFile, 'utf8')
  const { descriptor: gameDescriptor } = parse(gameSource, { filename: gameFile })
  const gameCompiled = compileScript(gameDescriptor, {
    id: 'settings-game-dom',
    inlineTemplate: true,
  }).content
  const gameComponent = harness._evaluate(gameCompiled, gameFile).default
  harness.overrides['./GameConfigPanel.vue'] = gameComponent
  harness.overrides['./AiSettingsPanel.vue'] = AiSettingsPanelStub
  harness.overrides['./UpdatePanel.vue'] = UpdatePanelStub
  harness.overrides['./FeedbackPanel.vue'] = FeedbackPanelStub
  harness.overrides['./AboutLegalNotices.vue'] = AboutLegalNoticesStub
  harness.overrides['./CollaborationPanel.vue'] = CollaborationPanelStub
  const settingsFile = path.join(d1Dir, 'views/SettingsView.vue')
  const settingsSource = fs.readFileSync(settingsFile, 'utf8')
  const { descriptor } = parse(settingsSource, { filename: settingsFile })
  const compiled = compileScript(descriptor, {
    id: 'settings-dom',
    inlineTemplate: true,
  }).content
  const settingsComponent = harness._evaluate(compiled, settingsFile).default
  const { root, ops } = createMiniDom()
  const renderer = vue.createRenderer(ops)
  const app = renderer.createApp({
    render: () =>
      vue.h(settingsComponent, {
        context,
        frozen: false,
        reloadContext,
        onDraftActive: () => {},
        onLeave: () => {},
        onOpenMaintenance: () => {},
      }),
  })
  app.component('el-card', DomCardStub)
  app.component('el-button', DomButtonStub)
  app.component('el-input', DomInputStub)
  app.component('el-checkbox', DomCheckboxStub)
  app.component('el-dialog', DomDialogStub)
  app.component('el-select', DomSelectStub)
  app.component('el-option', DomOptionStub)
  app.component('el-tag', DomTagStub)
  app.component('el-alert', DomAlertStub)
  app.component('el-date-picker', DomInputStub)
  app.component('el-table', DomCardStub)
  app.component('el-table-column', DomCardStub)
  app.mount(root)
  harness.runMounted()
  await settle()
  return {
    harness,
    app,
    root,
    ops,
    calls: fetchImpl.calls,
    settings: harness.window.__d1Settings,
    game: harness.window.__d1GameConfig,
  }
}

async function testSettingsClearSecretKeepsLaterInput() {
  const gate = deferred()
  const routes = settingsRoutes({
    'POST /api/local/ai/config/clear-secret': async () => {
      await gate.promise
      return jsonResponse(200, configFixture({ ai_config_version: 2, base_url: 'https://a/v1', model: 'm', has_secret: false, configured: false }))
    },
  })
  const { state } = await mountSettings({ routes })
  await settle()
  const pending = state.clearSecret()
  await settle()
  state.configForm.secret = 'later-secret'
  await settle()
  gate.resolve()
  await pending
  await settle()
  assert.equal(state.configForm.secret, 'later-secret', 'a later secret input is not cleared by the clear reply')
  ok('settings R09: a clear-secret reply never clears a later secret input')
}

async function testSettingsUnmountReleasesDraft() {
  const routes = settingsRoutes()
  const { state, emitted, harness } = await mountSettings({ routes })
  await settle()
  state.configForm.base_url = 'https://a/v1'
  state.configForm.model = 'm'
  await settle()
  assert.equal(state.draftActive.value, true)
  harness.unmount()
  assert.deepEqual(emitted.at(-1), ['draft-active', false])
  ok('settings R09: unmount releases the draft (does not leave a stale true)')
}

async function testGameConfigReadPreviewApplyBeforeAfter() {
  let previewBody
  let applyBody
  const routes = {
    'GET /api/local/config/class-games': () => jsonResponse(200, classGamesFixture()),
    'POST /api/local/config/preview': ({ body }) => {
      previewBody = body
      return jsonResponse(200, {
        expected_config_version: 1,
        normalized_change: body.change,
        changed: true,
        preview_token: 'gp',
        expires_at: 'x',
        before: { locations: [] },
        after: { locations: [{ kind: 'outdoor', name: '东操场' }] },
        calendar_diff: [],
        impact: { retained_header_count: 0, affected_plans: [], counts: {} },
      })
    },
    'POST /api/local/config/apply': ({ body }) => {
      applyBody = body
      return jsonResponse(200, { status: 'applied', request_id: body.request_id, config_version: 2, changed: true, affected_plan_ids: [], calendar_revision_id: null, game_revision_id: 'gr2' })
    },
  }
  const { state, emitted, hook } = await mountGameConfig({ routes })
  await settle()
  hook.addLocation()
  hook.setLocation(0, '东操场', 'outdoor', '注意安全')
  hook.setGameScope('户外为主')
  await settle()
  assert.equal(state.draftActive.value, true)
  await state.previewChange()
  await settle()
  assert.equal(previewBody.change.kind, 'class_games')
  assert.match(hook.beforeText(), /地点/)
  assert.ok(!hook.beforeText().includes('locations'))
  assert.match(hook.afterText(), /东操场/)
  await state.applyPreview()
  await settle()
  assert.equal(applyBody.preview_token, 'gp')
  assert.ok(emitted.some((event) => event[0] === 'applied'))
  ok('game config: read → edit → preview (real before/after) → apply')
}

async function testGameConfigFrozenBlocksWrites() {
  const routes = {
    'GET /api/local/config/class-games': () => jsonResponse(200, classGamesFixture()),
    'POST /api/local/config/preview': () => jsonResponse(200, {}),
  }
  const { state, props, hook, calls } = await mountGameConfig({ routes })
  await settle()
  props.frozen = true
  hook.addLocation()
  hook.setGameScope('x')
  await state.previewChange()
  await settle()
  assert.equal(callsTo(calls, 'POST', '/api/local/config/preview').length, 0)
  assert.equal(state.locations.value.length, 0)
  ok('game config R09: a frozen window blocks edits and previews')
}

async function testGameConfigConflictKeepsDraft() {
  const routes = {
    'GET /api/local/config/class-games': () =>
      jsonResponse(200, classGamesFixture({ change: { kind: 'class_games', locations: [{ kind: 'area', name: '服务端区域', guidance: null }], game_scope: null, guidance: null } })),
    'POST /api/local/config/preview': () => apiError(409, 'CONFIG_VERSION_CONFLICT', '版本冲突'),
  }
  const { state, hook } = await mountGameConfig({ routes })
  await settle()
  hook.setGameScope('我的草稿')
  await state.previewChange()
  await settle()
  assert.match(state.errorText.value, /配置已被其他操作更新/)
  assert.equal(hook.gameScope(), '我的草稿', 'a conflict keeps the draft')
  ok('game config R08: a version conflict keeps the unsaved draft')
}

// ---------------------------------------------------------------------------
async function testSettingsRealMountEmitsPerTermTargets() {
  const context = vue.reactive(contextFixture({
    terms: [
      { id: 't1', name: '第一学期', start_date: '2026-09-01', end_date: '2026-09-30', current_calendar_revision_id: 'r1' },
      { id: 't2', name: '第二学期', start_date: '2026-10-01', end_date: '2027-01-31', current_calendar_revision_id: 'r2' },
    ],
  }))
  const mounted = await mountSettingsWithGameConfigDom({
    routes: { 'GET /api/local/config/class-games': () => jsonResponse(200, classGamesFixture()) },
    context,
  })
  const settings = mounted.settings
  assert.equal(settings.draftTargets().length, 0, 'clean page has no targets')
  settings.setProfile('待处理姓名', '合成园所')
  await settle()
  const targets = settings.draftTargets().map((target) => `${target.kind}:${target.id ?? ''}`)
  assert.ok(targets.includes('profile:'), 'the edited name is a target')
  assert.ok(!targets.some((item) => item.startsWith('term:')), 'unchanged terms are not targets')
  mounted.harness.unmount()
  ok('#11 real mounted settings exposes the structured targets used by the notice')
}

async function testSettingsRealMountFailedRefreshRecovers() {
  let failReload = true
  let reloadAttempts = 0
  const applies = []
  const context = vue.reactive(contextFixture())
  const routes = {
    'GET /api/local/config/class-games': () => jsonResponse(200, classGamesFixture()),
    'POST /api/local/config/preview': ({ body }) => jsonResponse(200, {
      expected_config_version: 1,
      normalized_change: body.change,
      changed: true,
      preview_token: 'settings-token',
      expires_at: 'x',
      before: {},
      after: {},
      calendar_diff: [],
      impact: { retained_header_count: 0, affected_plans: [], counts: {} },
    }),
    'POST /api/local/config/apply': ({ body }) => {
      applies.push(body)
      return jsonResponse(200, {
        status: 'applied',
        request_id: body.request_id,
        config_version: 2,
        changed: true,
        affected_plan_ids: [],
        calendar_revision_id: null,
      })
    },
  }
  const mounted = await mountSettingsWithGameConfigDom({
    routes,
    context,
    reloadContext: async () => {
      reloadAttempts += 1
      if (failReload) throw new StubApiError(503, '合成配置读取失败', 'LOCAL_STORAGE_ERROR')
      Object.assign(context, contextFixture({
        profile: { id: 'u1', display_name: '已保存老师' },
        school_name: '示范幼儿园',
        config_version: 2,
      }))
      return context
    },
  })
  const settings = mounted.settings
  settings.setProfile('已保存老师', '示范幼儿园')
  await settle()
  await settings.confirmProfile()
  await settle()
  assert.equal(reloadAttempts, 1)
  assert.equal(settings.contextReloadFailed(), true)
  assert.equal(settings.pendingConfirm(), false)
  assert.equal(applies.length, 1, 'the failed read must not re-send the apply')
  settings.setClassDraft('失败期间的班级草稿')
  await settle()
  failReload = false
  settings.retryContextRead()
  await settle()
  await waitUntil(() => settings.contextReloadFailed() === false && reloadAttempts === 2, 'manual re-read succeeds')
  assert.equal(settings.classDraft(), '失败期间的班级草稿')
  assert.equal(applies.length, 1, 'manual re-read never re-sends the settings apply')
  mounted.harness.unmount()
  ok('#3 real mounted Vue: failed refresh is recoverable, keeps drafts, never re-applies')
}

// ---------------------------------------------------------------------------
// ---------------------------------------------------------------------------

function hostApi({ completeClose, closeState } = {}) {
  const calls = []
  let generationSeq = 0
  const closeHost = {
    currentId: null,
    state: 'idle',
    generation: 0,
    begin(id) {
      this.currentId = id
      this.state = 'pending'
      generationSeq += 1
      this.generation = generationSeq
      return this
    },
  }
  return {
    calls,
    closeHost,
    api: {
      get_bootstrap: async () => ({ bridge_protocol: 1, launch_token: 'T' }),
      page_ready: async () => ({ accepted: true }),
      complete_close: async (payload) => {
        calls.push({ name: 'complete_close', payload })
        if (completeClose) return completeClose(payload)
        const id = payload.close_request_id
        if (id !== closeHost.currentId || closeHost.state !== 'pending') {
          return { accepted: false, state: closeHost.state }
        }
        closeHost.state = payload.allow ? 'closing' : 'canceled'
        return { accepted: true, state: closeHost.state }
      },
      get_close_state: async (payload) => {
        calls.push({ name: 'get_close_state', payload })
        if (closeState) return closeState(payload)
        const id = payload.close_request_id
        if (!id || id !== closeHost.currentId || closeHost.state === 'idle') {
          return { state: 'unknown' }
        }
        return { state: closeHost.state, generation: closeHost.generation }
      },
    },
  }
}

function appTaskPages(pages) {
  return ({ url }) => {
    const cursor = query(url).get('cursor')
    const index = cursor ? Number(cursor.replace('cur', '')) : 0
    const items = pages[index] ?? []
    const next = index + 1 < pages.length ? `cur${index + 1}` : null
    return { items, next_cursor: next }
  }
}

async function mountApp({
  host = hostApi(),
  tasksPages = [[]],
  tasksError = false,
  tasksErrorCode = null,
  editor,
} = {}) {
  const harness = new Harness({
    overrides: {
      './client': {
        apiGet: async (path) => {
          if (String(path).startsWith('/api/local/ai/tasks')) {
            if (tasksErrorCode) throw new StubApiError(409, '无档案', tasksErrorCode)
            if (tasksError) throw new StubApiError(503, '任务读取失败', 'AI_EXECUTOR_UNAVAILABLE')
            return appTaskPages(tasksPages)({ url: String(path) })
          }
          if (String(path).startsWith('/api/local/ai/observation-tasks')) {
            return { items: [], next_cursor: null }
          }
          return contextFixture()
        },
        apiPost: async () => {
          throw new Error('unexpected apiPost')
        },
        ApiError: StubApiError,
        setSessionToken() {},
        sessionHeaders: () => ({}),
      },
    },
  })
  harness.window.pywebview = { api: host.api }
  const built = harness.setup('App.vue', {})
  if (editor) built.state.registerEditor(editor)
  return { harness, host, ...built }
}

async function testGameConfigResubmitAfterUnknownSameKey() {
  const applyBodies = []
  const routes = {
    'GET /api/local/config/class-games': () => jsonResponse(200, classGamesFixture()),
    'POST /api/local/config/preview': ({ body }) =>
      jsonResponse(200, {
        expected_config_version: 1,
        normalized_change: body.change,
        changed: true,
        preview_token: 'gp',
        expires_at: 'x',
        before: {},
        after: {},
        calendar_diff: [],
        impact: { retained_header_count: 0, affected_plans: [], counts: {} },
      }),
    'POST /api/local/config/apply': ({ body }) => {
      applyBodies.push(body)
      if (applyBodies.length === 1) throw new TypeError('network reset')
      return jsonResponse(200, {
        status: 'applied',
        request_id: body.request_id,
        config_version: 2,
        changed: true,
        affected_plan_ids: [],
        calendar_revision_id: null,
        game_revision_id: 'gr2',
      })
    },
    'GET /api/local/config/operations/*': () =>
      apiError(404, 'CONFIG_OPERATION_NOT_FOUND', '未知'),
  }
  const { state, hook } = await mountGameConfig({ routes })
  await settle()
  hook.addLocation()
  hook.setLocation(0, '东操场', 'outdoor', null)
  await state.previewChange()
  await settle()
  await state.applyPreview()
  await settle()
  assert.ok(state.pendingApply.value, 'pending apply kept')
  assert.equal(state.draftActive.value, true)
  // Cancel/preview must not discard the unresolved context.
  state.cancelDraft()
  await state.previewChange()
  await settle()
  assert.ok(state.pendingApply.value)
  // The same-key re-submit must actually run (recovery guard ≠ input guard).
  await hook.resubmitApply()
  await settle()
  assert.equal(applyBodies.length, 2)
  assert.equal(applyBodies[0].request_id, applyBodies[1].request_id)
  assert.equal(state.pendingApply.value, null)
  assert.equal(state.draftActive.value, false)
  ok('game config R08: an unknown apply re-submits with the same key/body and releases')
}

async function testGameConfigQuerySuccessReleasesDraft() {
  const routes = {
    'GET /api/local/config/class-games': () => jsonResponse(200, classGamesFixture()),
    'POST /api/local/config/preview': ({ body }) =>
      jsonResponse(200, {
        expected_config_version: 1,
        normalized_change: body.change,
        changed: true,
        preview_token: 'gp',
        expires_at: 'x',
        before: {},
        after: {},
        calendar_diff: [],
        impact: { retained_header_count: 0, affected_plans: [], counts: {} },
      }),
    'POST /api/local/config/apply': () => {
      throw new TypeError('network reset')
    },
    'GET /api/local/config/operations/*': () =>
      jsonResponse(200, {
        status: 'applied',
        request_id: 'r',
        config_version: 2,
        changed: true,
        affected_plan_ids: [],
        calendar_revision_id: null,
        game_revision_id: 'gr2',
      }),
  }
  const { state, hook } = await mountGameConfig({ routes })
  await settle()
  hook.setGameScope('户外为主')
  await state.previewChange()
  await settle()
  await state.applyPreview()
  await settle()
  assert.ok(state.pendingApply.value)
  await hook.queryApply()
  await settle()
  assert.equal(state.pendingApply.value, null)
  assert.equal(state.draftActive.value, false, 'a late draft=true must be superseded by the watcher')
  ok('game config R08: a receipt query resolves the apply and clears the emitted draft')
}

async function testGameConfigConfirmedIsServerState() {
  const routes = {
    'GET /api/local/config/class-games': () => jsonResponse(200, classGamesFixture()),
  }
  const { state, hook } = await mountGameConfig({ routes })
  await settle()
  hook.setGuidance('未提交的限制')
  await settle()
  assert.equal(state.draftActive.value, true)
  // A late re-read must keep the live draft AND keep ``confirmed`` as the real
  // server state (empty), not mark the live text as saved.
  await state.load()
  await settle()
  assert.equal(hook.guidance(), '未提交的限制')
  assert.equal(state.draftActive.value, true, 'confirmed is the server state, not the draft')
  ok('game config R08: confirmed is the real server revision, not a live draft snapshot')
}

async function testGameConfigInitialLoadGuard() {
  const gate = deferred()
  const routes = {
    'GET /api/local/config/class-games': async () => gate.promise,
  }
  const { state, hook } = await mountGameConfig({ routes })
  await settle()
  assert.equal(state.loaded.value, false)
  hook.addLocation()
  assert.equal(state.locations.value.length, 0, 'no edit before the first read completes')
  gate.resolve(jsonResponse(200, classGamesFixture()))
  await settle()
  assert.equal(state.loaded.value, true)
  hook.addLocation()
  assert.equal(state.locations.value.length, 1)
  ok('game config R09: the first read is guarded (late initial load cannot wipe input)')
}

async function testSettingsCommittedVersionFeedsFirstGamePreview() {
  let serverVersion = 1
  let classGames = classGamesFixture()
  const previews = []
  const applies = []
  const routes = {
    'GET /api/local/config/class-games': () => jsonResponse(200, classGames),
    'POST /api/local/config/preview': ({ body }) => {
      previews.push(body)
      if (body.expected_config_version !== serverVersion) {
        return apiError(409, 'CONFIG_VERSION_CONFLICT', '版本冲突')
      }
      return jsonResponse(200, {
        expected_config_version: body.expected_config_version,
        normalized_change: body.change,
        changed: true,
        preview_token: body.change.kind === 'class_games' ? 'game-token' : 'settings-token',
        expires_at: 'x',
        before: {},
        after: {},
        calendar_diff: [],
        impact: {
          retained_header_count: 0,
          affected_plans: [],
          weekly_plans: [],
          weekly_retained_header_count: 0,
          counts: {},
        },
      })
    },
    'POST /api/local/config/apply': ({ body }) => {
      applies.push(body)
      if (body.expected_config_version !== serverVersion) {
        return apiError(409, 'CONFIG_VERSION_CONFLICT', '版本冲突')
      }
      serverVersion += 1
      if (body.change.kind === 'class_games') {
        classGames = classGamesFixture({
          config_version: serverVersion,
          game_revision_id: 'gr2',
          revision_no: 2,
          change: body.change,
        })
      } else {
        classGames = classGamesFixture({
          config_version: serverVersion,
          change: classGames.change,
        })
      }
      return jsonResponse(200, {
        status: 'applied',
        request_id: body.request_id,
        config_version: serverVersion,
        changed: true,
        affected_plan_ids: [],
        calendar_revision_id: null,
        game_revision_id: body.change.kind === 'class_games' ? 'gr2' : null,
      })
    },
  }
  const { calls, settings, game } = await mountSettingsWithGameConfigDom({ routes })
  await settle()
  assert.ok(settings)
  assert.ok(game)
  assert.equal(game.current().config_version, 1)
  const readsBefore = callsTo(calls, 'GET', '/api/local/config/class-games').length
  settings.setProfile('李老师', '示范幼儿园')
  await settle()
  await settings.previewProfile()
  await settle()
  await settings.applyPreview()
  await settle()
  await waitUntil(
    () => game.current().config_version === 2,
    'known ordinary config version in the game panel',
  )
  assert.equal(
    callsTo(calls, 'GET', '/api/local/config/class-games').length,
    readsBefore,
    'the mounted game panel uses the known commit instead of re-reading class games',
  )
  game.setGameScope('户外为主')
  await game.previewChange()
  await settle()
  assert.equal(previews.length, 2)
  assert.equal(previews[1].change.kind, 'class_games')
  assert.equal(previews[1].expected_config_version, 2)
  await game.applyPreview()
  await settle()
  assert.equal(applies.length, 2)
  assert.equal(applies[1].expected_config_version, 2)
  assert.equal(serverVersion, 3)
  assert.equal(game.current().config_version, 3)
  assert.match(game.messageText(), /新配置版本 v3/)
  ok('settings→game config: first preview uses the local v1→v2 commit; one apply advances once')
}

async function testGameConfigKnownCommitStillConflictsOnExternalChange() {
  let loads = 0
  const previews = []
  const routes = {
    'GET /api/local/config/class-games': () => {
      loads += 1
      return jsonResponse(
        200,
        classGamesFixture({ config_version: loads === 1 ? 1 : 3 }),
      )
    },
    'POST /api/local/config/preview': ({ body }) => {
      previews.push(body)
      return apiError(409, 'CONFIG_VERSION_CONFLICT', '版本冲突')
    },
  }
  const { state, hook } = await mountGameConfig({
    routes,
    props: { committedConfigVersion: { from: 1, to: 2 } },
  })
  await settle()
  assert.equal(hook.current().config_version, 2)
  hook.setGameScope('外部更新前的草稿')
  await state.previewChange()
  await settle()
  assert.equal(previews.length, 1)
  assert.equal(previews[0].expected_config_version, 2)
  assert.match(state.errorText.value, /配置已被其他操作更新/)
  assert.equal(hook.gameScope(), '外部更新前的草稿')
  assert.equal(state.preview.value, null)
  assert.equal(hook.current().config_version, 3)
  assert.equal(loads, 2)
  ok('game config: a known adjacent commit never hides a later external change')
}

async function testGameConfigKnownCommitPreservesExistingPreviewBinding() {
  let serverVersion = 1
  const previews = []
  const applies = []
  const routes = {
    'GET /api/local/config/class-games': () =>
      jsonResponse(200, classGamesFixture({ config_version: serverVersion })),
    'POST /api/local/config/preview': ({ body }) => {
      previews.push(body)
      if (body.expected_config_version !== serverVersion) {
        return apiError(409, 'CONFIG_VERSION_CONFLICT', '版本冲突')
      }
      return jsonResponse(200, {
        expected_config_version: body.expected_config_version,
        normalized_change: body.change,
        changed: true,
        preview_token: 'game-token',
        expires_at: 'x',
        before: {},
        after: {},
        calendar_diff: [],
        impact: { retained_header_count: 0, affected_plans: [], counts: {} },
      })
    },
    'POST /api/local/config/apply': ({ body }) => {
      applies.push(body)
      return apiError(409, 'CONFIG_VERSION_CONFLICT', '版本冲突')
    },
  }
  const { state, hook, props } = await mountGameConfig({ routes })
  await settle()
  hook.setGameScope('旧的预览草稿')
  await state.previewChange()
  await settle()
  assert.ok(state.preview.value)
  const originalPreview = state.preview.value
  serverVersion = 2
  props.committedConfigVersion = { from: 1, to: 2 }
  await settle()
  assert.equal(hook.current().config_version, 1)
  assert.equal(state.preview.value, originalPreview)
  assert.equal(state.preview.value.expected_config_version, 1)
  await state.applyPreview()
  await settle()
  assert.equal(applies.length, 1)
  assert.equal(applies[0].expected_config_version, 1)
  assert.match(state.errorText.value, /配置已被其他操作更新/)
  assert.equal(hook.gameScope(), '旧的预览草稿')
  assert.equal(state.preview.value, null)
  assert.equal(hook.current().config_version, 2)
  assert.equal(previews.length, 1)
  ok('game config: a known commit never rebases an existing preview/apply binding')
}

async function testCloseKeepsWaitingWithLiveTasks() {
  const host = hostApi()
  const app = await mountApp({ host, tasksPages: [[taskFixture({ status: 'dispatching' })]] })
  host.closeHost.begin('c1')
  const closing = app.state.onRequestClose('c1')
  await settle()
  await waitUntil(() => app.state.closeChoiceVisible.value, 'close task choice')
  assert.equal(app.state.closeChoice.value.requestId, 'c1')
  assert.equal(
    host.calls.filter((call) => call.name === 'complete_close' && call.payload.allow === true).length,
    0,
  )
  app.state.resolveCloseTaskChoice('keep_waiting')
  await closing
  const deny = host.calls.filter((call) => call.name === 'complete_close')
  assert.equal(deny.length, 1)
  assert.equal(deny[0].payload.allow, false)
  ok('close: live AI tasks force the 继续等待 choice before any allow')
}

async function testCloseProbePagesLiveTasks() {
  // The live task is on the second page: a first-page-only read would allow.
  const host = hostApi()
  const app = await mountApp({
    host,
    tasksPages: [
      [taskFixture({ id: 'old', status: 'succeeded' })],
      [taskFixture({ id: 'live', status: 'dispatching' })],
    ],
  })
  host.closeHost.begin('c2')
  const closing = app.state.onRequestClose('c2')
  await settle()
  await waitUntil(() => app.state.closeChoiceVisible.value, 'close choice from page 2')
  app.state.resolveCloseTaskChoice('stop_and_exit')
  await closing
  const allow = host.calls.filter((call) => call.name === 'complete_close' && call.payload.allow === true)
  assert.equal(allow.length, 1)
  assert.equal(allow[0].payload.task_choice, 'stop_and_exit')
  ok('close R12: an active task past the first page still forces the choice')
}

async function testCloseProbeErrorIsConservative() {
  const host = hostApi()
  const app = await mountApp({ host, tasksError: true })
  host.closeHost.begin('c3')
  const closing = app.state.onRequestClose('c3')
  await settle()
  await waitUntil(() => app.state.closeChoiceVisible.value, 'close choice on probe error')
  app.state.resolveCloseTaskChoice('keep_waiting')
  await closing
  assert.equal(
    host.calls.filter((call) => call.name === 'complete_close' && call.payload.allow === true).length,
    0,
  )
  ok('close R12: a failed live-task read is conservative (never "no tasks")')
}

async function testCloseChoiceAbortCancelsWithoutAnsweringOldRequest() {
  const host = hostApi()
  const app = await mountApp({ host, tasksPages: [[taskFixture({ status: 'dispatching' })]] })
  host.closeHost.begin('c4')
  const closing = app.state.onRequestClose('c4')
  await settle()
  await waitUntil(() => app.state.closeChoiceVisible.value, 'close choice c4')
  // The host authoritatively aborts the request while the dialog is open.
  app.state.onCloseAborted('c4', 'timeout')
  await settle()
  assert.equal(app.state.closeChoiceVisible.value, false, 'abort retires the dialog')
  await closing
  // No allow was ever sent for the aborted request.
  assert.equal(
    host.calls.filter((call) => call.name === 'complete_close' && call.payload.allow === true).length,
    0,
  )
  assert.equal(app.state.closeLocked.value, false)
  ok('close R13: an abort cancels the pending choice without answering the old request')
}

async function testCloseStopAndExitSendsTaskChoice() {
  const host = hostApi()
  const app = await mountApp({ host, tasksPages: [[taskFixture({ status: 'dispatching' })]] })
  host.closeHost.begin('c5')
  const closing = app.state.onRequestClose('c5')
  await settle()
  await waitUntil(() => app.state.closeChoiceVisible.value, 'close choice c5')
  app.state.resolveCloseTaskChoice('stop_and_exit')
  await closing
  const allow = host.calls.filter((call) => call.name === 'complete_close' && call.payload.allow === true)
  assert.equal(allow[0].payload.task_choice, 'stop_and_exit')
  assert.equal(app.state.closeFinalAllowed.value, true)
  ok('close: 停止等待并退出 passes task_choice=stop_and_exit to the host barrier')
}

async function testCloseUninitializedNoProfileSkipsTaskChoice() {
  const host = hostApi()
  const app = await mountApp({
    host,
    tasksPages: [[taskFixture({ status: 'dispatching' })]],
  })
  // No local profile yet: the page can never have tasks, so the reviewed D1
  // close path runs unchanged.
  app.state.bootState.value = 'uninitialized'
  host.closeHost.begin('c9')
  await app.state.onRequestClose('c9')
  assert.equal(app.state.closeChoiceVisible.value, false)
  const allow = host.calls.filter(
    (call) => call.name === 'complete_close' && call.payload.allow === true,
  )
  assert.equal(allow.length, 1)
  ok('close R12: an uninitialised profile never shows the AI task choice')
}

async function testCloseLocalProfileRequiredIsNoTasks() {
  const host = hostApi()
  const app = await mountApp({ host, tasksErrorCode: 'LOCAL_PROFILE_REQUIRED' })
  host.closeHost.begin('c10')
  await app.state.onRequestClose('c10')
  assert.equal(app.state.closeChoiceVisible.value, false)
  const allow = host.calls.filter(
    (call) => call.name === 'complete_close' && call.payload.allow === true,
  )
  assert.equal(allow.length, 1)
  ok('close R12: LOCAL_PROFILE_REQUIRED is "no tasks"; any other error stays conservative')
}

async function testLeaveSavesBodyThenBlocksOnCandidateDraft() {
  const order = []
  const editor = {
    isDirty: () => order.length === 0,
    identity: () => 'p1:0',
    settle: async () => {},
    saveCurrent: async () => {
      order.push('save')
      return 'saved'
    },
    blockingDraft: () => ({ kind: 'candidate', message: '候选预览有未采用的编辑' }),
  }
  const app = await mountApp({ editor })
  app.state.view.value = { name: 'editor', planDate: '2026-10-19', mode: 'open' }
  const result = await app.state.leaveForAction('calendar', () => 'left')
  assert.equal(result, 'stayed')
  assert.deepEqual(order, ['save'])
  ok('leave: body save runs first, then a candidate draft keeps the page')
}

// ---------------------------------------------------------------------------
// EditorView (R10/R11)
// ---------------------------------------------------------------------------

async function mountEditor({ routes, props = {} }) {
  const fetchImpl = router(routes)
  const harness = new Harness({ fetchImpl })
  const built = harness.setup('views/EditorView.vue', {
    context: contextFixture(),
    planDate: '2026-10-19',
    initialMode: 'open',
    frozen: false,
    ...props,
  })
  harness.runMounted()
  return { harness, ...built, calls: fetchImpl.calls }
}

async function testEditorOpenCandidateSavesDirtyBodyFirst() {
  let patchBody = null
  const routes = {
    'GET /api/daily-plans/by-date': () => jsonResponse(200, planFixture()),
    'PATCH /api/daily-plans/p1': ({ body }) => {
      patchBody = body
      return jsonResponse(200, planFixture({ current_content_version: 4 }))
    },
  }
  const { state, calls } = await mountEditor({ routes })
  await settle()
  state.form.value.group_activity.process = '新过程'
  state.touchEpoch()
  await settle()
  await state.openCandidate('candX')
  await settle()
  assert.ok(patchBody, 'the dirty body was saved before opening the candidate')
  assert.equal(state.candidateOpen.value, true)
  assert.equal(callsTo(calls, 'PATCH', '/api/daily-plans/p1').length, 1)
  ok('editor R10: opening a candidate first saves the body')
}

async function testEditorOpenCandidateBlocksWhenSaveFails() {
  const routes = {
    'GET /api/daily-plans/by-date': () => jsonResponse(200, planFixture()),
    'PATCH /api/daily-plans/p1': () => apiError(409, 'VERSION_CONFLICT', '冲突'),
  }
  const { state } = await mountEditor({ routes })
  await settle()
  state.form.value.group_activity.process = '新过程'
  state.touchEpoch()
  await settle()
  await state.openCandidate('candX')
  await settle()
  assert.equal(state.candidateOpen.value, false, 'a failed save never opens a candidate')
  ok('editor R10: a failed save blocks opening the candidate')
}

async function testEditorAdoptIgnoresExternalPlanResponse() {
  const routes = {
    'GET /api/daily-plans/by-date': () => jsonResponse(200, planFixture()),
    'GET /api/daily-plans/p1': () => jsonResponse(200, planFixture({ current_content_version: 4 })),
  }
  const { state, calls } = await mountEditor({ routes })
  await settle()
  // The editor moved to another plan before the adopt reply lands.
  state.plan.value = planFixture({ id: 'pOther' })
  await state.onCandidateAdopted({ plan_id: 'p1', content_version: 4 }, state.editEpoch.value)
  await settle()
  assert.equal(state.plan.value.id, 'pOther', 'an external-plan reply never rewrites the current plan')
  assert.equal(callsTo(calls, 'GET', '/api/daily-plans/p1').length, 0)
  ok('editor R11: an adopt reply for another plan is ignored entirely')
}

async function testEditorAdoptAppliesWhenEpochMatches() {
  const routes = {
    'GET /api/daily-plans/by-date': () => jsonResponse(200, planFixture()),
    'GET /api/daily-plans/p1': () =>
      jsonResponse(200, planFixture({ current_content_version: 4, content: { id: 'cc2', version: 4, raw_lesson_plan: null, split_baseline: null, adopted_content: { group_activity: { process: '采用后的过程' } }, editor_id: 'u1', created_at: 'x' } })),
  }
  const { state } = await mountEditor({ routes })
  await settle()
  await state.onCandidateAdopted({ plan_id: 'p1', content_version: 4 }, state.editEpoch.value)
  await settle()
  assert.equal(state.plan.value.current_content_version, 4)
  assert.equal(state.form.value.group_activity.process, '采用后的过程')
  ok('editor: an adopt result updates the body when planId + editEpoch still match')
}

async function testEditorAdoptKeepsNewInputWhenEpochChanged() {
  const routes = {
    'GET /api/daily-plans/by-date': () => jsonResponse(200, planFixture()),
    'GET /api/daily-plans/p1': () =>
      jsonResponse(200, planFixture({ current_content_version: 4, content: { id: 'cc2', version: 4, raw_lesson_plan: null, split_baseline: null, adopted_content: { group_activity: { process: '采用后的过程' } }, editor_id: 'u1', created_at: 'x' } })),
  }
  const { state } = await mountEditor({ routes })
  await settle()
  const epoch = state.editEpoch.value
  state.rawLessonPlan.value = '新原文'
  state.form.value.reflection = '新反思'
  state.touchEpoch()
  await settle()
  await state.onCandidateAdopted({ plan_id: 'p1', content_version: 4 }, epoch)
  await settle()
  assert.equal(state.form.value.reflection, '新反思')
  assert.equal(state.rawLessonPlan.value, '新原文')
  // R11: the baseline/version are NOT advanced on a mismatch; the existing
  // conflict protection was entered instead.
  assert.equal(state.phase.value, 'conflict')
  assert.equal(state.baseline.value.version, 3, 'the baseline stays on the pre-adopt version')
  assert.ok(state.conflict.value && state.conflict.value.server !== null)
  ok('editor R11: a mismatched adopt reply keeps input+baseline and surfaces the conflict')
}

function savedSplitPlan(overrides = {}) {
  return planFixture({
    current_content_version: 4,
    content: {
      id: 'cc2', version: 4, raw_lesson_plan: '合成原教案',
      split_baseline: { group_activity_process: '拆分原过程' },
      adopted_content: { group_activity: { process: '拆分原过程' } },
      editor_id: 'u1', created_at: 'x',
    },
    ...overrides,
  })
}

function splitAdoptionResult(overrides = {}) {
  return {
    changed: true, plan_id: 'p1', content_id: 'cc2', content_version: 4,
    candidate_id: 'cand1', selected_targets: ['group_activity'], request_id: 'adopt-1',
    ...overrides,
  }
}

function splitAdoptionOrigin(overrides = {}) {
  return { planId: 'p1', candidateId: 'cand1', taskType: 'daily_lesson_split', targetGrade: 'small', ...overrides }
}

/** Connect the real editor and task-panel methods with Vue's normal queued
 * prop propagation. Every write still goes through the controlled fetch API. */
async function mountSplitContinuation({ server = savedSplitPlan(), readServer, createTask, routes = {}, editorRoutes = {} } = {}) {
  const editor = await mountEditor({ routes: {
    'GET /api/daily-plans/by-date': () => jsonResponse(200, server),
    'GET /api/daily-plans/p1': readServer ?? (() => jsonResponse(200, server)),
    ...editorRoutes,
  } })
  await settle()
  let saves = 0
  const panel = await mountTaskPanel({
    routes: tasksRouter([[]], {
      'POST /api/daily-plans/p1/ai-tasks': createTask ?? (({ body }) => jsonResponse(200, taskFixture({
        task_type: body.task_type,
        input_summary: { content_version: body.expected_content_version, target_grade: body.target_grade, dependency_hash: 'dep' },
      }))),
      ...routes,
    }),
    props: { hasSplitBaseline: false, pollVisibleMs: 60_000, pollHiddenMs: 60_000 },
    saveCurrent: async () => { saves += 1; return 'unchanged' },
    onEmit: (event, value) => {
      if (event === 'draft-active') editor.state.aiTaskDraftActive.value = value
    },
  })
  const stopProps = vue.watchEffect(() => {
    panel.props.planId = editor.state.plan.value?.id ?? ''
    panel.props.planGrade = editor.state.planGrade.value
    panel.props.contentVersion = editor.state.plan.value?.current_content_version ?? 0
    panel.props.hasRaw = editor.state.hasRaw.value
    panel.props.hasProcess = editor.state.hasProcess.value
    panel.props.hasSplitBaseline = !!editor.state.plan.value?.content.split_baseline?.group_activity_process?.trim()
    panel.props.frozen = editor.props.frozen
  })
  editor.harness.unmounts.push(stopProps)
  editor.state.aiTaskPanelRef.value = { continueAfterSplit: panel.state.continueAfterSplit }
  editor.state.candidateId.value = 'cand1'
  // Deliberately differ from the source: continuation follows the accepted
  // split's grade, not a later selector change in the AI panel.
  panel.state.targetGrade.value = 'large'
  await settle()
  return { editor, panel, saves: () => saves, posts: () => callsTo(panel.calls, 'POST', '/api/daily-plans/p1/ai-tasks') }
}

async function testSplitAdoptionContinuesOnceWithSavedVersionAndSourceGrade() {
  const { editor, panel, saves, posts } = await mountSplitContinuation()
  const result = splitAdoptionResult()
  const origin = splitAdoptionOrigin()
  const epoch = editor.state.editEpoch.value
  await Promise.all([
    editor.state.onCandidateAdopted(result, epoch, origin),
    editor.state.onCandidateAdopted(result, epoch, origin),
  ])
  await settle()
  assert.equal(posts().length, 1, 'concurrent duplicate adoption events start one adaptation')
  assert.deepEqual(plain(posts()[0].body), {
    request_id: 'uuid-1', task_type: 'daily_process_adapt', expected_content_version: 4, target_grade: 'small',
  })
  assert.equal(saves(), 0, 'the accepted split is already saved; continuation never re-saves the editor')
  assert.equal(editor.state.form.value.group_activity.process, '拆分原过程', 'creation never auto-adopts an adaptation result')
  assert.equal(editor.state.plan.value.content.split_baseline.group_activity_process, '拆分原过程')
  panel.state.tasks.value = [] // Completion/removal must not release the editor's adoption deduplication.
  await editor.state.onCandidateAdopted(result, epoch, origin)
  await settle()
  assert.equal(posts().length, 1, 'a later duplicate receipt does not start a second task')
  ok('split continuation: saved version + source grade, zero extra saves, one create across duplicate receipts')
}

async function testSplitContinuationRejectsUnrelatedAdoptionOrigins() {
  const cases = [
    ['unchanged adoption', splitAdoptionResult({ changed: false }), splitAdoptionOrigin()],
    ['other activities', splitAdoptionResult(), splitAdoptionOrigin({ taskType: 'daily_other_activities' })],
    ['adaptation adoption', splitAdoptionResult(), splitAdoptionOrigin({ taskType: 'daily_process_adapt' })],
    ['missing origin', splitAdoptionResult(), undefined],
    ['origin plan mismatch', splitAdoptionResult(), splitAdoptionOrigin({ planId: 'pOther' })],
    ['origin candidate mismatch', splitAdoptionResult(), splitAdoptionOrigin({ candidateId: 'candOther' })],
    ['different current candidate', splitAdoptionResult({ candidate_id: 'candOther' }), splitAdoptionOrigin({ candidateId: 'candOther' })],
    ['missing source grade', splitAdoptionResult(), splitAdoptionOrigin({ targetGrade: null })],
    ['unknown source grade', splitAdoptionResult(), splitAdoptionOrigin({ targetGrade: 'unknown' })],
  ]
  for (const [name, result, origin] of cases) {
    const { editor, posts } = await mountSplitContinuation()
    await editor.state.onCandidateAdopted(result, editor.state.editEpoch.value, origin)
    await settle()
    assert.equal(posts().length, 0, name)
  }
  ok('split continuation: only a changed adoption of the current split with a valid source grade can continue')
}

async function testSplitContinuationRejectsWrongReturnedVersionOrBaseline() {
  const cases = [
    ['newer server version', savedSplitPlan({ current_content_version: 5 })],
    ['older server version', savedSplitPlan({ current_content_version: 3 })],
    ['other server plan', savedSplitPlan({ id: 'pOther' })],
    ['missing split baseline', savedSplitPlan({ content: { ...savedSplitPlan().content, split_baseline: null } })],
    ['empty split baseline', savedSplitPlan({ content: { ...savedSplitPlan().content, split_baseline: { group_activity_process: '  ' } } })],
  ]
  for (const [name, server] of cases) {
    const { editor, posts } = await mountSplitContinuation({ server })
    await editor.state.onCandidateAdopted(splitAdoptionResult(), editor.state.editEpoch.value, splitAdoptionOrigin())
    await settle()
    assert.equal(posts().length, 0, name)
  }
  ok('split continuation: exact saved version, plan identity and nonempty split baseline are required')
}

async function testSplitContinuationRejectsChangesDuringServerRead() {
  for (const change of ['plan', 'epoch', 'frozen', 'candidate-id', 'history-busy', 'history-settling', 'composing', 'unmount']) {
    const gate = deferred()
    const { editor, posts } = await mountSplitContinuation({ readServer: () => gate.promise })
    const epoch = editor.state.editEpoch.value
    const adoption = editor.state.onCandidateAdopted(splitAdoptionResult(), epoch, splitAdoptionOrigin())
    await settle()
    if (change === 'plan') editor.state.plan.value = planFixture({ id: 'pOther' })
    if (change === 'epoch') {
      editor.state.form.value.reflection = '等待期间的新输入'
      editor.state.touchEpoch()
    }
    if (change === 'frozen') editor.props.frozen = true
    if (change === 'candidate-id') editor.state.candidateId.value = 'candOther'
    if (change === 'history-busy') editor.state.historyBusy.value = true
    if (change === 'history-settling') editor.state.historySettling.value = true
    if (change === 'composing') editor.state.composing.value = true
    if (change === 'unmount') editor.harness.unmount()
    gate.resolve(jsonResponse(200, savedSplitPlan()))
    await adoption
    await settle()
    assert.equal(posts().length, 0, `${change} changed while reading the adopted version`)
    if (change === 'epoch') {
      assert.equal(editor.state.form.value.reflection, '等待期间的新输入')
      assert.equal(editor.state.phase.value, 'conflict')
    }
  }
  ok('split continuation: plan/candidate changes, newer input, history restore, composition, closing and unmount invalidate pending work')
}

async function testSplitContinuationRechecksAfterVuePropPropagation() {
  for (const change of ['dirty', 'epoch', 'frozen', 'version', 'candidate', 'candidate-id', 'history-busy', 'history-settling', 'composing']) {
    const { editor, posts } = await mountSplitContinuation()
    const stop = vue.watch(() => editor.state.plan.value?.current_content_version, (version) => {
      if (version !== 4) return
      if (change === 'dirty') editor.state.form.value.reflection = '同一轮更新中的新草稿'
      if (change === 'epoch') editor.state.touchEpoch()
      if (change === 'frozen') editor.props.frozen = true
      if (change === 'version') editor.state.plan.value.current_content_version = 5
      if (change === 'candidate') editor.state.candidateOpen.value = true
      if (change === 'candidate-id') editor.state.candidateId.value = 'candOther'
      if (change === 'history-busy') editor.state.historyBusy.value = true
      if (change === 'history-settling') editor.state.historySettling.value = true
      if (change === 'composing') editor.state.composing.value = true
    }, { flush: 'post' })
    await editor.state.onCandidateAdopted(splitAdoptionResult(), editor.state.editEpoch.value, splitAdoptionOrigin())
    await settle()
    stop()
    assert.equal(posts().length, 0, `${change} after applyPlan but before continuation`)
  }
  ok('split continuation: Vue update boundary rechecks input, identity, history restore and composing barriers')
}

async function testSplitContinuationPanelEnforcesIdentityAndTaskGuards() {
  const input = { planId: 'p1', contentVersion: 4, targetGrade: 'small' }
  for (const guard of ['not-current', 'plan', 'version', 'frozen', 'baseline', 'process', 'live', 'creating', 'pending']) {
    let saves = 0
    const { state, props, calls } = await mountTaskPanel({
      routes: tasksRouter([[]]),
      props: { contentVersion: 4, hasSplitBaseline: true, pollVisibleMs: 60_000 },
      saveCurrent: async () => { saves += 1; return 'unchanged' },
    })
    await settle()
    if (guard === 'plan') props.planId = 'pOther'
    if (guard === 'version') props.contentVersion = 5
    if (guard === 'frozen') props.frozen = true
    if (guard === 'baseline') props.hasSplitBaseline = false
    if (guard === 'process') props.hasProcess = false
    if (guard === 'live') state.tasks.value = [liveTask({ task_type: 'daily_process_adapt' })]
    if (guard === 'creating') state.creating.value = { daily_process_adapt: true }
    if (guard === 'pending') state.pendingCreates.value = { daily_process_adapt: { requestId: 'original', body: { task_type: 'daily_process_adapt' } } }
    assert.equal(await state.continueAfterSplit(input, () => guard !== 'not-current'), false, guard)
    assert.equal(callsTo(calls, 'POST', '/api/daily-plans/').length, 0, guard)
    assert.equal(saves, 0, `${guard} does not invoke body saving`)
  }
  ok('split continuation panel: exact identity/version and existing live/creating/pending/frozen guards apply')
}

function continuationLeaveProbe(editor) {
  const bridge = editor.emitted.find((event) => event[0] === 'register-editor')?.[1]
  assert.ok(bridge, 'use the real bridge registered by EditorView')
  const { LeaveCoordinator } = editor.harness._require('../leave', path.join(d1Dir, 'views', 'X.vue'))
  const blocked = []
  let navigations = 0
  const coordinator = new LeaveCoordinator(bridge, { onBlocked: (draft) => blocked.push(draft) })
  return {
    bridge, blocked, navigations: () => navigations,
    changeDate: () => coordinator.requestLeave({ kind: 'date', run: () => { navigations += 1; return 'left' } }),
  }
}

async function testSplitContinuationInFlightBlocksLeaveUntilTaskAccepted() {
  const gate = deferred()
  const { editor, panel, posts, saves } = await mountSplitContinuation({ createTask: () => gate.promise })
  const leave = continuationLeaveProbe(editor)
  const adoption = editor.state.onCandidateAdopted(splitAdoptionResult(), editor.state.editEpoch.value, splitAdoptionOrigin())
  await waitUntil(() => posts().length === 1, 'automatic create is in flight')
  await settle()
  assert.equal(panel.state.panelBusy.value, true)
  assert.equal(editor.state.aiTaskDraftActive.value, true, 'the real panel draft-active event reaches the editor')
  assert.match(leave.bridge.blockingDraft().message, /AI 任务.*提交/)
  assert.equal(await leave.changeDate(), 'stayed', 'in-flight creation must not lose its request on navigation')
  assert.equal(leave.navigations(), 0)
  assert.equal(leave.blocked.at(-1).kind, 'history')
  gate.resolve(jsonResponse(200, taskFixture({ id: 'adaptAccepted', task_type: 'daily_process_adapt' })))
  await adoption
  await settle()
  assert.equal(panel.state.liveCount.value, 1, 'the accepted task is still running')
  assert.equal(panel.state.panelBusy.value, false)
  assert.equal(editor.state.aiTaskDraftActive.value, false)
  assert.equal(leave.bridge.blockingDraft(), null, 'a running accepted task is not an unresolved submission')
  assert.equal(await leave.changeDate(), 'left')
  assert.equal(leave.navigations(), 1)
  assert.equal(posts().length, 1)
  assert.equal(saves(), 0)
  ok('split continuation leave: in-flight create blocks navigation; accepted running task releases the barrier')
}

async function testSplitContinuationUnknownCreateStaysPendingWithoutResend() {
  let receiptFound = false
  const queriedKeys = []
  const { editor, panel, posts, saves } = await mountSplitContinuation({
    createTask: () => { throw new TypeError('synthetic lost create reply') },
    routes: { 'GET /api/local/ai/operations/*': ({ path: receiptPath }) => {
      const requestId = decodeURIComponent(receiptPath.split('/').at(-1))
      queriedKeys.push(requestId)
      return receiptFound
        ? jsonResponse(200, {
          request_id: requestId, operation_kind: 'ai_task_create', committed_at: 'x',
          result: taskFixture({ id: 'adaptRecovered', task_type: 'daily_process_adapt' }),
        })
        : apiError(404, 'AI_OPERATION_NOT_FOUND', 'not committed yet')
    } },
  })
  const leave = continuationLeaveProbe(editor)
  const epoch = editor.state.editEpoch.value
  await editor.state.onCandidateAdopted(splitAdoptionResult(), epoch, splitAdoptionOrigin())
  await settle()
  assert.equal(posts().length, 1)
  const pending = plain(panel.state.pendingCreates.value.daily_process_adapt)
  assert.equal(pending.body.expected_content_version, 4)
  assert.equal(pending.body.target_grade, 'small')
  assert.equal(editor.state.aiTaskDraftActive.value, true)
  assert.equal(await leave.changeDate(), 'stayed', 'unknown creation retains its pending request on the page')
  assert.equal(leave.navigations(), 0)
  assert.match(leave.blocked.at(-1).message, /AI 任务.*结果待核对/)
  await editor.state.onCandidateAdopted(splitAdoptionResult(), epoch, splitAdoptionOrigin())
  await panel.state.continueAfterSplit({ planId: 'p1', contentVersion: 4, targetGrade: 'small' }, () => true)
  await panel.state.queryCreate('daily_process_adapt')
  await settle()
  assert.equal(posts().length, 1, 'duplicates and a missing receipt never silently re-send a paid request')
  assert.deepEqual(plain(panel.state.pendingCreates.value.daily_process_adapt), pending, 'original request id and body remain pending')
  assert.equal(await leave.changeDate(), 'stayed', 'a missing receipt keeps the leave barrier')
  receiptFound = true
  await panel.state.queryCreate('daily_process_adapt')
  await settle()
  assert.deepEqual(queriedKeys, [pending.requestId, pending.requestId], 'both queries use the original create key')
  assert.equal(panel.state.pendingCreates.value.daily_process_adapt, undefined)
  assert.equal(panel.state.liveCount.value, 1)
  assert.equal(editor.state.aiTaskDraftActive.value, false)
  assert.equal(leave.bridge.blockingDraft(), null)
  assert.equal(await leave.changeDate(), 'left', 'same-key receipt recovery releases the leave barrier')
  assert.equal(leave.navigations(), 1)
  assert.equal(posts().length, 1, 'recovery only reads the original receipt')
  assert.equal(saves(), 0)
  ok('split continuation: unknown create blocks leaving without resend; same-key receipt recovery releases the page')
}

// ---------------------------------------------------------------------------
// Runner
// ---------------------------------------------------------------------------

async function testUnknownSplitAdaptRetryQueriesWithoutNewRequest() {
  const plan = savedSplitPlan()
  const task = taskFixture({
    id: 'unknown-adapt',
    task_type: 'daily_process_adapt',
    status: 'succeeded',
    candidate_id: 'cand-adapt',
    execution: {
      id: 'exec-adapt', generation: 1, ai_config_version: 1,
      personal_revision: 1, contract_version: 1, default_revision: 1, attempt_no: 1,
    },
    input_summary: {
      content_version: 4,
      target_grade: 'small',
      dependency_hash: 'adapt-dep',
      source_split_candidate_id: 'cand-split',
      source_split_content_version: 4,
      source_split_target_grade: 'small',
    },
  })
  const adapted = adaptCandidate({
    id: 'cand-adapt',
    task_id: 'unknown-adapt',
    execution_id: 'exec-adapt',
    latest_content_version: 4,
    raw_candidate: { process: '查询后的适龄过程' },
    source: {
      content_version: 4,
      target_grade: 'small',
      dependency_hash: 'adapt-dep',
      dependencies: { source_split_candidate_id: 'cand-split' },
      source_excerpt: { source_split_candidate_id: 'cand-split', process: '拆分原过程' },
    },
  })
  const { state, calls } = await mountEditor({
    routes: {
      'GET /api/daily-plans/by-date': () => jsonResponse(200, plan),
      'GET /api/daily-plans/p1': () => jsonResponse(200, plan),
      'GET /api/local/ai/tasks/unknown-adapt': () => jsonResponse(200, task),
      'GET /api/daily-plans/p1/ai-candidates/cand-adapt': () => jsonResponse(200, adapted),
    },
  })
  await settle()
  state.splitFlow.value = {
    splitTaskId: 'split-task',
    splitCandidateId: 'cand-split',
    planId: 'p1',
    contentVersion: 4,
    targetGrade: 'small',
    adaptTaskId: 'unknown-adapt',
    status: 'unknown',
  }
  await state.retrySplitAdapt()
  await settle()
  assert.equal(
    callsTo(calls, 'POST', '/api/daily-plans/p1/ai-tasks').length,
    0,
    'an unknown adapt retry only reads the existing task',
  )
  assert.equal(state.splitFlow.value.status, 'ready')
  assert.equal(state.splitFlow.value.process, '查询后的适龄过程')

  state.splitFlow.value = {
    ...state.splitFlow.value,
    adaptTaskId: undefined,
    status: 'unknown',
  }
  await state.retrySplitAdapt()
  await settle()
  assert.equal(
    callsTo(calls, 'POST', '/api/daily-plans/p1/ai-tasks').length,
    0,
    'a lost create without a task id never creates a new request',
  )
  assert.match(state.splitFlow.value.message, /查询原回执/)
  ok('split unknown: retry queries the existing task and never shortcuts a new request')
}

async function testHistoricalSplitCandidateRestoresLinkedAdaptAndSurvivesOtherCandidates() {
  const plan = savedSplitPlan()
  const splitTask = taskFixture({
    id: 'historical-split',
    task_type: 'daily_lesson_split',
    status: 'succeeded',
    candidate_id: 'cand-split',
    input_summary: {
      content_version: 4,
      target_grade: 'small',
      dependency_hash: 'split-dep',
    },
  })
  const adaptTask = taskFixture({
    id: 'historical-adapt',
    task_type: 'daily_process_adapt',
    status: 'succeeded',
    candidate_id: 'cand-adapt',
    execution: {
      id: 'exec-adapt', generation: 1, ai_config_version: 1,
      personal_revision: 1, contract_version: 1, default_revision: 1, attempt_no: 1,
    },
    input_summary: {
      content_version: 4,
      target_grade: 'small',
      dependency_hash: 'adapt-dep',
      source_split_candidate_id: 'cand-split',
      source_split_content_version: 4,
      source_split_target_grade: 'small',
    },
  })
  const split = splitCandidate({
    id: 'cand-split',
    task_id: 'historical-split',
    latest_content_version: 4,
    source: {
      content_version: 4,
      target_grade: 'small',
      dependency_hash: 'split-dep',
      dependencies: { raw_lesson_plan: '合成原教案' },
      source_excerpt: { raw_lesson_plan: '合成原教案' },
    },
    raw_candidate: {
      group_activity: {
        theme: '主题A', objectives: '目标A', preparation: '准备A',
        key_points: '重点A', difficult_points: '难点A', process: '拆分原过程',
      },
    },
  })
  const adapted = adaptCandidate({
    id: 'cand-adapt',
    task_id: 'historical-adapt',
    execution_id: 'exec-adapt',
    latest_content_version: 4,
    raw_candidate: { process: '已保存的适龄过程' },
    source: {
      content_version: 4,
      target_grade: 'small',
      dependency_hash: 'adapt-dep',
      dependencies: { source_split_candidate_id: 'cand-split' },
      source_excerpt: { source_split_candidate_id: 'cand-split', process: '拆分原过程' },
    },
  })
  const { state } = await mountEditor({
    routes: {
      'GET /api/daily-plans/by-date': () => jsonResponse(200, plan),
      'GET /api/daily-plans/p1': () => jsonResponse(200, plan),
      'GET /api/local/ai/tasks': () => jsonResponse(200, {
        items: [splitTask, adaptTask],
        next_cursor: null,
      }),
      'GET /api/daily-plans/p1/ai-candidates/cand-split': () => jsonResponse(200, split),
      'GET /api/daily-plans/p1/ai-candidates/cand-adapt': () => jsonResponse(200, adapted),
    },
  })
  await settle()
  await state.openCandidate('cand-split', 'daily_lesson_split')
  await settle()
  assert.equal(state.splitFlow.value?.status, 'ready', 'historical linkage is rebuilt from tasks')
  assert.equal(state.splitFlow.value?.process, '已保存的适龄过程')
  assert.equal(state.splitFlow.value?.historical, false)
  await state.openCandidate('other-candidate', 'daily_other_activities')
  await settle()
  assert.equal(state.splitFlow.value?.splitCandidateId, 'cand-split', 'opening another candidate keeps the split relation')
  await state.openCandidate('cand-split', 'daily_lesson_split')
  await settle()
  assert.equal(state.splitFlow.value?.status, 'ready')
  assert.equal(state.splitFlow.value?.process, '已保存的适龄过程')
  ok('split history: task-linked original/adapt result survives candidate switches and page ref loss')
}

async function testPreAdoptionSplitGeneratedChainOnceAndBound() {
  const splitTask = taskFixture({
    id: 'split-task',
    task_type: 'daily_lesson_split',
    status: 'succeeded',
    candidate_id: 'cand-split',
    input_summary: {
      content_version: 4,
      target_grade: 'small',
      dependency_hash: 'dep-split',
    },
  })
  const adaptTask = taskFixture({
    id: 'adapt-task',
    task_type: 'daily_process_adapt',
    status: 'pending',
    candidate_id: null,
    input_summary: {
      content_version: 4,
      target_grade: 'small',
      dependency_hash: 'dep-adapt',
    },
  })
  const adaptSucceeded = {
    ...adaptTask,
    status: 'succeeded',
    candidate_id: 'cand-adapt',
    execution: {
      id: 'exec-adapt',
      generation: 1,
      ai_config_version: 1,
      personal_revision: 1,
      contract_version: 1,
      default_revision: 1,
      attempt_no: 1,
    },
  }
  const split = splitCandidate({
    id: 'cand-split',
    task_id: 'split-task',
    latest_content_version: 4,
    source: {
      content_version: 4,
      target_grade: 'small',
      dependency_hash: 'dep-split',
      dependencies: { raw_lesson_plan: '合成原教案' },
      source_excerpt: { raw_lesson_plan: '合成原教案' },
    },
    raw_candidate: {
      group_activity: {
        theme: '主题A', objectives: '目标A', preparation: '准备A',
        key_points: '重点A', difficult_points: '难点A', process: '拆分原过程',
      },
    },
  })
  const adapted = adaptCandidate({
    id: 'cand-adapt',
    task_id: 'adapt-task',
    execution_id: 'exec-adapt',
    latest_content_version: 4,
    raw_candidate: { process: '适龄完整过程' },
    source: {
      content_version: 4,
      target_grade: 'small',
      dependency_hash: 'dep-adapt',
      dependencies: { source_split_candidate_id: 'cand-split' },
      source_excerpt: { source_split_candidate_id: 'cand-split', process: '拆分原过程' },
    },
  })
  const { editor, posts } = await mountSplitContinuation({
    createTask: ({ body }) => jsonResponse(200, {
      ...adaptTask,
      input_summary: {
        ...adaptTask.input_summary,
        content_version: body.expected_content_version,
        target_grade: body.target_grade,
      },
    }),
    editorRoutes: {
      'GET /api/daily-plans/p1/ai-candidates/cand-split': () => jsonResponse(200, split),
      'GET /api/daily-plans/p1/ai-candidates/cand-adapt': () => jsonResponse(200, adapted),
    },
  })
  await editor.state.onSplitGenerated(splitTask)
  await settle()
  assert.equal(posts().length, 1, 'a live split starts exactly one adapt task')
  assert.equal(posts()[0].body.source_candidate_id, 'cand-split')
  assert.equal(posts()[0].body.target_grade, 'small')
  assert.equal(editor.state.candidateOpen.value, false, 'a generated candidate never opens a modal by itself')
  assert.equal(editor.state.splitFlow.value.status, 'pending')
  await editor.state.onSplitGenerated(splitTask)
  await settle()
  assert.equal(posts().length, 1, 'duplicate/late split events never start a second task')
  const splitGroup = {
    theme: '主题A', objectives: '目标A', preparation: '准备A',
    key_points: '重点A', difficult_points: '难点A', process: '拆分原过程',
  }
  editor.state.form.value.group_activity = { ...splitGroup }
  editor.state.splitFlow.value = {
    ...editor.state.splitFlow.value,
    sourceGroup: { ...splitGroup },
    originalProcess: '拆分原过程',
    autoFilled: true,
  }
  await editor.state.onAdaptUpdated(adaptSucceeded)
  await settle()
  assert.equal(editor.state.splitFlow.value.status, 'ready')
  assert.equal(editor.state.splitFlow.value.process, '适龄完整过程')
  assert.equal(
    editor.state.form.value.group_activity.process,
    '拆分原过程',
    'the reviewed result is not written into the draft before acceptance',
  )
  assert.equal(
    editor.state.splitProcessSegments.value.map((segment) => segment.text).join(''),
    '适龄完整过程',
    'the one main process shows the in-memory reviewed result',
  )
  assert.ok(editor.state.splitProcessSegments.value.some((segment) => segment.changed))
  assert.equal(editor.state.splitReviewStale.value, false)
  assert.equal(editor.state.splitCancelStale.value, false)

  const wrong = adaptCandidate({
    ...adapted,
    source: {
      ...adapted.source,
      dependencies: { source_split_candidate_id: 'cand-other' },
      source_excerpt: { source_split_candidate_id: 'cand-other' },
    },
  })
  const { editor: wrongEditor } = await mountSplitContinuation({
    createTask: ({ body }) => jsonResponse(200, {
      ...adaptTask,
      input_summary: {
        ...adaptTask.input_summary,
        content_version: body.expected_content_version,
        target_grade: body.target_grade,
      },
    }),
    editorRoutes: {
      'GET /api/daily-plans/p1/ai-candidates/cand-split': () => jsonResponse(200, split),
      'GET /api/daily-plans/p1/ai-candidates/cand-adapt': () => jsonResponse(200, wrong),
    },
  })
  await wrongEditor.state.onSplitGenerated(splitTask)
  await settle()
  await wrongEditor.state.onAdaptUpdated(adaptSucceeded)
  await settle()
  assert.equal(wrongEditor.state.splitFlow.value.status, 'failed', 'a different split source cannot populate the review')
  ok('split chain: live split opens candidate and starts one bound adapt; wrong/late source is rejected')
}

async function testHistoricalRunningSplitCannotGainAutoChainFromPolling() {
  const running = liveTask({
    id: 'historical-split',
    task_type: 'daily_lesson_split',
    candidate_id: null,
  })
  const succeeded = taskFixture({
    id: 'historical-split',
    task_type: 'daily_lesson_split',
    status: 'succeeded',
    candidate_id: 'historical-candidate',
  })
  let reads = 0
  const { harness, calls } = await mountTaskPanel({
    routes: {
      'GET /api/local/ai/tasks': () => {
        reads += 1
        return jsonResponse(200, {
          items: [reads === 1 ? running : succeeded],
          next_cursor: null,
        })
      },
      'GET /api/local/ai/prompts': () => jsonResponse(200, { items: promptsFixture() }),
    },
    saveCurrent: async () => 'unchanged',
  })
  await settle()
  assert.equal(reads, 1, 'initial mount sees the historical running split')
  await harness.window.__d1AiTasks.refresh()
  await settle()
  assert.ok(reads >= 2, 'the next read sees its success')
  assert.equal(
    callsTo(calls, 'POST', '/api/daily-plans/p1/ai-tasks').length,
    0,
    'read-only polling never grants split auto-chain rights',
  )
  ok('split chain: a historical running split that later succeeds does not start adapt')
}

async function testOtherSectionTriggerCarriesTargetAndInstruction() {
  const { state, calls } = await mountTaskPanel({
    routes: tasksRouter([[]], {
      'POST /api/daily-plans/p1/ai-tasks': ({ body }) =>
        jsonResponse(202, taskFixture({
          task_type: body.task_type,
          input_summary: {
            content_version: body.expected_content_version,
            target_grade: body.target_grade,
            target_section: body.target_section,
            dependency_hash: 'dep',
          },
        })),
    }),
    props: { contentVersion: 4 },
    saveCurrent: async () => 'unchanged',
  })
  await settle()
  await state.triggerOtherSection('morning_talk', '只改谈话，保留问题数量')
  await settle()
  const posts = callsTo(calls, 'POST', '/api/daily-plans/p1/ai-tasks')
  assert.equal(posts.length, 1, 'one targeted section task is created')
  assert.equal(posts[0].body.task_type, 'daily_other_activities')
  assert.equal(posts[0].body.target_section, 'morning_talk')
  assert.equal(posts[0].body.revision_instruction, '只改谈话，保留问题数量')
  ok('section AI: selected column and instruction enter the create body and idempotent request')
}

async function testAiTaskUsesPostSaveVersionAndRejectsLateInput() {
  // Normal path: the protective save advances the real content version and the
  // task body must carry that post-save version, not the version from before.
  const first = await mountTaskPanel({
    routes: tasksRouter([[]], {
      'POST /api/daily-plans/p1/ai-tasks': ({ body }) =>
        jsonResponse(202, taskFixture({
          task_type: body.task_type,
          input_summary: {
            content_version: body.expected_content_version,
            target_grade: body.target_grade,
            target_section: body.target_section,
            dependency_hash: 'dep',
          },
        })),
    }),
    props: { contentVersion: 3, hasUnsavedChanges: () => false },
    saveCurrent: async () => { first.props.contentVersion = 4; return 'saved' },
  })
  await settle()
  await first.state.triggerOtherSection('morning_talk', '')
  await settle()
  let posts = callsTo(first.calls, 'POST', '/api/daily-plans/p1/ai-tasks')
  assert.equal(posts.length, 1)
  assert.equal(posts[0].body.expected_content_version, 4, 'AI input uses the version produced by this save')

  // Shared-save race: saveCurrent resolves an in-flight save that captured an
  // earlier snapshot while the live form kept changing. Do not register AI on
  // the older saved content; keep the input and require an explicit save.
  let lateInput = false
  const second = await mountTaskPanel({
    routes: tasksRouter([[]], {
      'POST /api/daily-plans/p1/ai-tasks': ({ body }) =>
        jsonResponse(202, taskFixture({
          task_type: body.task_type,
          input_summary: {
            content_version: body.expected_content_version,
            target_grade: body.target_grade,
            dependency_hash: 'dep',
          },
        })),
    }),
    props: { contentVersion: 4, hasUnsavedChanges: () => lateInput },
    saveCurrent: async () => { lateInput = true; return 'saved' },
  })
  await settle()
  await second.state.triggerOtherSection('morning_talk', '')
  await settle()
  posts = callsTo(second.calls, 'POST', '/api/daily-plans/p1/ai-tasks')
  assert.equal(posts.length, 0, 'no AI request is built from the earlier saved snapshot')
  assert.match(
    second.state.createError.value.daily_other_activities,
    /未保存输入.*请先保存/,
    'the teacher is told to save the later input explicitly',
  )
  ok('daily AI: uses the current post-save version and never the earlier shared-save snapshot')
}

async function testSplitSourceContinuationCarriesCandidateWithoutSavedBaselineGate() {
  let saves = 0
  const { state, calls } = await mountTaskPanel({
    routes: tasksRouter([[]], {
      'POST /api/daily-plans/p1/ai-tasks': ({ body }) =>
        jsonResponse(202, taskFixture({
          task_type: body.task_type,
          input_summary: {
            content_version: body.expected_content_version,
            target_grade: body.target_grade,
            dependency_hash: 'dep',
          },
        })),
    }),
    props: { contentVersion: 4, hasProcess: false, hasSplitBaseline: false },
    saveCurrent: async () => { saves += 1; return 'unchanged' },
  })
  await settle()
  const task = await state.continueAfterSplit({
    planId: 'p1',
    contentVersion: 4,
    targetGrade: 'small',
    sourceCandidateId: 'cand-split',
  }, () => true)
  await settle()
  const posts = callsTo(calls, 'POST', '/api/daily-plans/p1/ai-tasks')
  assert.ok(task, 'the pre-adoption adapt task is accepted')
  assert.equal(posts.length, 1)
  assert.equal(posts[0].body.task_type, 'daily_process_adapt')
  assert.equal(posts[0].body.source_candidate_id, 'cand-split')
  assert.equal(saves, 0, 'the unsaved split candidate is never written to the plan first')
  ok('split chain: the split candidate id is the adapt source; no saved process/baseline or extra save is required')
}

async function testOtherSectionGateKeepsOneLiveTaskPerPlanType() {
  const { state, harness } = await mountTaskPanel({
    routes: tasksRouter([[]]),
    props: { contentVersion: 4 },
    saveCurrent: async () => 'unchanged',
  })
  await settle()
  state.tasks.value = [
    liveTask({
      task_type: 'daily_other_activities',
      input_summary: {
        content_version: 4,
        target_grade: 'middle',
        target_section: 'morning_games',
        dependency_hash: 'dep',
      },
    }),
  ]
  const reason = harness.window.__d1AiTasks.blockedReason('daily_other_activities', 'morning_talk')
  assert.match(reason, /该类型已有任务进行中/)
  assert.match(reason, /查询|等待/)
  assert.match(
    harness.window.__d1AiTasks.blockedReason('daily_other_activities', 'morning_games'),
    /该类型已有任务进行中/,
    'the existing one-live-task-per-plan-type constraint stays authoritative',
  )
  ok('section AI: one live task per plan/type remains blocked with a recoverable Chinese reason')
}

async function testTargetSectionSelectionAndInlineDiff() {
  const ai = await loadAiHelpers()
  const candidate = {
    task_type: 'daily_other_activities',
    available_targets: ['morning_games', 'morning_talk'],
  }
  assert.deepEqual(ai.defaultSelectedTargets(candidate, 'morning_talk'), ['morning_talk'])
  assert.deepEqual(ai.defaultSelectedTargets(candidate), ['morning_games', 'morning_talk'])
  const harness = new Harness()
  const pc = harness._require('../process-compare', path.join(d1Dir, 'views', 'X.vue'))
  const diff = pc.inlineDiff('1. 导入\n观察', '1. 导入\n观察并比较')
  assert.ok(diff.after.some((part) => part.changed && part.text.includes('并比较')))
  assert.ok(diff.before.some((part) => !part.changed && part.text.includes('导入')))
  const paragraphs = pc.inlineDiff('长段落原过程。', '长段落原过程，加入比较与表达。')
  assert.ok(paragraphs.after.some((part) => part.changed && part.text.includes('比较')))
  ok('candidate helpers: only the selected board is selected; same-paragraph changes get inline diff segments')
}

function splitReviewGroup(preparation = '8个纸筒') {
  return {
    theme: '纸筒探索',
    objectives: '目标A',
    preparation,
    key_points: '重点A',
    difficult_points: '难点A',
    process: '一、导入\n师：看纸筒。\n二、探索\n师：摸一摸。\n三、结束',
  }
}

function splitReviewPlan({ version = 1, group = null, raw = '合成原教案', baseline = null } = {}) {
  return planFixture({
    current_content_version: version,
    content: {
      id: `cc${version}`,
      version,
      raw_lesson_plan: raw,
      split_baseline: baseline,
      adopted_content: group ? { group_activity: { ...group } } : {},
      editor_id: 'u1',
      created_at: 'x',
    },
  })
}

function v3AdaptDetail({
  id = 'cand-v3-adapt',
  taskId = 'v3-adapt',
  executionId = 'exec-v3',
  process,
  sourceProcess,
  baselineProcess = sourceProcess,
  change = { operation: 'no_change' },
  overrides = {},
} = {}) {
  return adaptCandidate({
    id,
    task_id: taskId,
    execution_id: executionId,
    contract_version: 2,
    latest_content_version: 1,
    raw_candidate: {
      process_change: change,
      group_activity: { process },
    },
    source: {
      content_version: 1,
      target_grade: 'middle',
      dependency_hash: 'dep-v3',
      dependencies: {
        source_split_candidate_id: 'cand-split',
        adapt_protocol: 'stage_v3',
        adapt_source_revision: 5,
      },
      source_excerpt: {
        source_split_candidate_id: 'cand-split',
        source_split_candidate_process: baselineProcess,
        process: sourceProcess,
        split_baseline: { group_activity_process: baselineProcess },
      },
    },
    ...overrides,
  })
}
async function mountReviewedSplitDraft(options = {}) {
  const sourceGroup = options.sourceGroup ?? splitReviewGroup('8个纸筒')
  const draftGroup = options.draftGroup ?? sourceGroup
  let server = options.server ?? splitReviewPlan()
  const previews = []
  const adopts = []
  const patches = []
  let previewCalls = 0
  let editorState = null
  const routes = {
    'GET /api/daily-plans/by-date': () => jsonResponse(200, server),
    'GET /api/daily-plans/p1': () => jsonResponse(200, server),
    ...(options.adaptDetail ? {
      [`GET /api/daily-plans/p1/ai-candidates/${options.adaptDetail.id}`]: () =>
        jsonResponse(200, options.adaptDetail),
    } : {}),
    'POST /api/daily-plans/p1/ai-candidates/cand-split/preview-adoption': ({ body }) => {
      previewCalls += 1
      previews.push(body)
      if (options.previewOverride) {
        const override = options.previewOverride({ body, previewCalls, state: editorState })
        if (override) return override
      }
      return jsonResponse(200, {
        preview_token: `tok-${previewCalls}`,
        expires_at: 'x',
        content_version: body.expected_content_version,
        candidate_id: 'cand-split',
        selected_targets: body.selected_targets,
        before: {},
        after: {},
        warnings: [],
      })
    },    'POST /api/daily-plans/p1/ai-candidates/cand-split/adopt': ({ body }) => {
      adopts.push(body)
      if (options.adoptOverride) {
        return options.adoptOverride({ body, server, previews })
      }
      const preview = previews[previews.length - 1]
      const group = preview?.edited_candidate?.group_activity ?? sourceGroup
      const version = server.current_content_version + 1
      server = splitReviewPlan({
        version,
        group,
        raw: server.content.raw_lesson_plan,
        baseline: { group_activity_process: sourceGroup.process },
      })
      return jsonResponse(200, {
        changed: true,
        plan_id: 'p1',
        content_id: `cc${version}`,
        content_version: version,
        candidate_id: 'cand-split',
        selected_targets: ['group_activity'],
        request_id: body.request_id,
      })
    },
    'PATCH /api/daily-plans/p1': ({ body }) => {
      patches.push(body)
      const version = server.current_content_version + 1
      server = planFixture({
        current_content_version: version,
        content: {
          id: `cc${version}`,
          version,
          raw_lesson_plan: body.raw_lesson_plan,
          split_baseline: server.content.split_baseline,
          adopted_content: body.adopted_content,
          editor_id: 'u1',
          created_at: 'x',
        },
      })
      return jsonResponse(200, server)
    },
  }
  const { state, harness } = await mountEditor({ routes })
  editorState = state
  await settle()
  state.form.value.group_activity = { ...draftGroup }
  state.splitFlow.value = {
    splitTaskId: 'split-task',
    splitCandidateId: 'cand-split',
    planId: 'p1',
    contentVersion: server.current_content_version,
    targetGrade: 'middle',
    status: 'ready',
    sourceGroup: { ...sourceGroup },
    originalProcess: sourceGroup.process,
    process: sourceGroup.process,
    autoFilled: true,
    sourceRawLesson: server.content.raw_lesson_plan ?? '',
  }
  state.touchEpoch()
  await settle()
  return { state, harness, previews, adopts, patches, sourceGroup, getServer: () => server }
}
async function testV3SplitAdaptNoChangeIsIncomplete() {
  const plan = splitReviewPlan()
  const sourceGroup = splitReviewGroup()
  const task = taskFixture({
    id: 'v3-adapt',
    task_type: 'daily_process_adapt',
    status: 'succeeded',
    candidate_id: 'cand-v3-adapt',
    execution: {
      id: 'exec-v3', generation: 1, ai_config_version: 1,
      personal_revision: 1, contract_version: 2, default_revision: 1, attempt_no: 1,
    },
    input_summary: {
      content_version: 1,
      target_grade: 'middle',
      dependency_hash: 'dep-v3',
      source_split_candidate_id: 'cand-split',
    },
  })
  const detail = v3AdaptDetail({
    process: sourceGroup.process,
    sourceProcess: sourceGroup.process,
  })
  const { state, calls } = await mountEditor({
    routes: {
      'GET /api/daily-plans/by-date': () => jsonResponse(200, plan),
      'GET /api/daily-plans/p1': () => jsonResponse(200, plan),
      'GET /api/daily-plans/p1/ai-candidates/cand-v3-adapt': () => jsonResponse(200, detail),
    },
  })
  await settle()
  state.form.value.group_activity = { ...sourceGroup }
  state.splitFlow.value = {
    splitTaskId: 'split-task',
    splitCandidateId: 'cand-split',
    planId: 'p1',
    contentVersion: 1,
    targetGrade: 'middle',
    adaptTaskId: 'v3-adapt',
    status: 'pending',
    sourceGroup: { ...sourceGroup },
    originalProcess: sourceGroup.process,
    autoFilled: true,
    sourceRawLesson: plan.content.raw_lesson_plan ?? '',
  }
  await state.onAdaptUpdated(task)
  await settle()
  const flow = state.splitFlow.value
  assert.equal(flow.status, 'ready')
  assert.equal(flow.adaptProtocol, 'stage_v3')
  assert.equal(flow.adaptNewRule, true)
  assert.equal(flow.adaptCandidateId, 'cand-v3-adapt')
  assert.equal(flow.requirementUnmet, true)
  assert.match(state.splitRequirementNote.value, /未达标/)
  assert.equal(state.splitReviewStale.value, false)
  assert.equal(
    state.splitProcessSegments.value.map((segment) => segment.text).join(''),
    sourceGroup.process,
  )
  assert.equal(state.splitProcessHasChanges.value, false)
  await state.adoptSplitAdaptInline()
  await settle()
  assert.equal(
    callsTo(calls, 'POST', '/api/daily-plans/p1/ai-candidates/cand-split/preview-adoption').length,
    0,
  )
  assert.match(state.splitAdoptError.value, /未达标/)
  ok('v3 split chain: no_change is visible as 未达标, unred, and not adopted')
}

async function testV3MergedAdoptionLinksAdaptCandidate() {
  const sourceGroup = splitReviewGroup()
  const changed = sourceGroup.process + '\n四、分享\n师：说说你的发现。'
  const detail = v3AdaptDetail({
    id: 'cand-v3-adapt',
    taskId: 'v3-adapt',
    executionId: 'exec-v3',
    process: changed,
    sourceProcess: sourceGroup.process,
  })
  const task = taskFixture({
    id: 'v3-adapt',
    task_type: 'daily_process_adapt',
    status: 'succeeded',
    candidate_id: 'cand-v3-adapt',
    execution: {
      id: 'exec-v3', generation: 1, ai_config_version: 1,
      personal_revision: 1, contract_version: 2, default_revision: 1, attempt_no: 1,
    },
    input_summary: {
      content_version: 1,
      target_grade: 'middle',
      dependency_hash: 'dep-v3',
      source_split_candidate_id: 'cand-split',
    },
  })
  const { state, previews, adopts } = await mountReviewedSplitDraft({
    sourceGroup,
    adaptDetail: detail,
  })
  state.splitFlow.value = {
    ...state.splitFlow.value,
    status: 'pending',
    adaptTaskId: 'v3-adapt',
    process: undefined,
    processChange: null,
  }
  await state.onAdaptUpdated(task)
  await settle()
  assert.equal(state.splitFlow.value.status, 'ready')
  assert.equal(state.splitFlow.value.adaptProtocol, 'stage_v3')
  assert.equal(state.splitFlow.value.adaptNewRule, true)
  assert.equal(state.splitFlow.value.adaptCandidateId, 'cand-v3-adapt')
  await state.adoptSplitAdaptInline()
  await settle()
  assert.equal(previews.length, 1)
  assert.equal(previews[0].source_adapt_candidate_id, 'cand-v3-adapt')
  assert.equal(previews[0].edited_candidate.group_activity.process, changed)
  assert.equal(adopts.length, 1)
  assert.equal(adopts[0].preview_token, 'tok-1')
  assert.equal(state.splitFlow.value.applied, true)
  assert.equal(state.splitFlow.value.savedWithoutAdaptation, false)
  ok('stage_v3 merged adoption: onAdaptUpdated propagates the link; preview carries it; its token is adopted')
}
async function testV3MergedAdoptionAlreadySavedReportsNoDuplicateWrite() {
  const sourceGroup = splitReviewGroup()
  const changed = sourceGroup.process + '\n四、分享\n师：说说你的发现。'
  const alreadySaved = splitReviewPlan({
    version: 2,
    group: { ...sourceGroup, process: changed },
    raw: '合成原教案',
    baseline: { group_activity_process: sourceGroup.process },
  })
  const { state, harness, adopts } = await mountReviewedSplitDraft({
    sourceGroup,
    server: alreadySaved,
    adoptOverride: ({ body }) => jsonResponse(200, {
      changed: false,
      plan_id: 'p1',
      content_id: 'cc2',
      content_version: 2,
      candidate_id: 'cand-split',
      selected_targets: ['group_activity'],
      request_id: body.request_id,
    }),
  })
  state.splitFlow.value = {
    ...state.splitFlow.value,
    adaptProtocol: 'stage_v3',
    adaptNewRule: true,
    adaptCandidateId: 'cand-v3-adapt',
    process: changed,
  }
  await settle()
  await state.adoptSplitAdaptInline()
  await settle()
  assert.equal(adopts.length, 1)
  assert.equal(state.splitFlow.value.applied, true)
  assert.match(state.splitFlow.value.message, /此前已保存/)
  assert.match(state.splitFlow.value.message, /无需重复写入/)
  assert.equal(
    harness.messages.some((message) => /此前已保存/.test(message)),
    true,
    'the idempotent adoption is reported as an explicit success',
  )
  assert.equal(state.splitAdoptError.value, '')
  ok('stage_v3 merged adoption: an already committed result is a successful no-op')
}
async function testStageV2MergedAdoptionOmitsNewLink() {
  const { state, previews, adopts, sourceGroup } = await mountReviewedSplitDraft()
  const changed = sourceGroup.process + '\n四、分享\n师：说说你的发现。'
  state.splitFlow.value = {
    ...state.splitFlow.value,
    adaptProtocol: 'stage_v2',
    adaptNewRule: false,
    process: changed,
  }
  await settle()
  await state.adoptSplitAdaptInline()
  await settle()
  assert.equal(previews.length, 1)
  assert.equal(
    Object.prototype.hasOwnProperty.call(previews[0], 'source_adapt_candidate_id'),
    false,
    'stage_v2 never sends the new merged link',
  )
  assert.equal(adopts.length, 1)
  assert.equal(state.splitFlow.value.applied, true)
  ok('stage_v2 merged adoption: old protocol keeps the historical no-link path')
}
async function testStageV3MergedValidation422KeepsReview() {
  const reason = '拆分适龄校验未通过：第二环节没有实际教学调整'
  const { state, previews, adopts, sourceGroup } = await mountReviewedSplitDraft({
    previewOverride: () => apiError(422, 'VALIDATION_ERROR', reason),
  })
  const changed = sourceGroup.process + '\n四、分享\n师：说说你的发现。'
  state.splitFlow.value = {
    ...state.splitFlow.value,
    adaptProtocol: 'stage_v3',
    adaptNewRule: true,
    adaptCandidateId: 'cand-v3-adapt',
    process: changed,
  }
  await settle()
  await state.adoptSplitAdaptInline()
  await settle()
  assert.equal(previews.length, 1)
  assert.equal(adopts.length, 0)
  assert.equal(state.splitFlow.value.applied, undefined)
  assert.match(state.splitAdoptError.value, /拆分适龄校验未通过/)
  assert.match(state.splitAdoptError.value, /第二环节没有实际教学调整/)
  assert.equal(
    state.form.value.group_activity.process,
    sourceGroup.process,
    'the live draft is retained',
  )
  assert.equal(
    state.splitProcessSegments.value.map((segment) => segment.text).join(''),
    changed,
    'the review is retained for further editing',
  )
  ok('stage_v3 merged 422: backend reason shown; review/draft retained; no adopted success')
}
async function testV3DraftSaveKeepsDraftWithoutSourceLink() {
  const changedSuffix = '\n四、分享\n师：说说你的发现。'
  const first = await mountReviewedSplitDraft()
  const changed = first.sourceGroup.process + changedSuffix
  first.state.splitFlow.value = {
    ...first.state.splitFlow.value,
    adaptProtocol: 'stage_v3',
    adaptNewRule: true,
    adaptCandidateId: 'cand-v3-adapt',
    process: changed,
  }
  await settle()
  const saved = await first.state.saveCurrent({ adoptReviewedSplit: true })
  assert.equal(saved, 'saved')
  assert.equal(
    Object.prototype.hasOwnProperty.call(
      first.previews[0],
      'source_adapt_candidate_id',
    ),
    false,
    'a normal split draft save never sends the merged adapt link',
  )
  assert.equal(first.previews[0].edited_candidate.group_activity.process, changed)
  assert.equal(first.state.form.value.group_activity.process, changed)
  assert.equal(first.state.splitFlow.value.applied, true)

  const second = await mountReviewedSplitDraft()
  const original = second.sourceGroup.process
  second.state.splitFlow.value = {
    ...second.state.splitFlow.value,
    adaptProtocol: 'stage_v3',
    adaptNewRule: true,
    adaptCandidateId: 'cand-v3-adapt',
    requirementUnmet: true,
    process: changed,
    reviewTouched: true,
  }
  second.state.form.value.group_activity.process = original
  second.state.touchEpoch()
  await settle()
  assert.equal(second.state.activeReviewedProcess.value, null)
  assert.equal(second.state.splitReviewReverted.value, true)
  const reverted = await second.state.saveCurrent({ adoptReviewedSplit: true })
  assert.equal(reverted, 'saved')
  assert.equal(
    Object.prototype.hasOwnProperty.call(
      second.previews[0],
      'source_adapt_candidate_id',
    ),
    false,
  )
  assert.equal(
    second.previews[0].edited_candidate.group_activity.process,
    original,
    'the reverted baseline is saved as a draft',
  )
  assert.equal(second.state.form.value.group_activity.process, original)
  assert.equal(second.state.splitFlow.value.savedWithoutAdaptation, true)
  assert.equal(second.state.splitStillWithoutAdaptation.value, true)
  ok('v3 draft save: no source link is sent and a reverted baseline is preserved as a draft')
}

async function testV3GenericAdaptNoChangeWarnsAndKeepsDraft() {
  const plan = splitReviewPlan({ group: splitReviewGroup() })
  const sourceGroup = splitReviewGroup()
  const editor = await loadEditorHelpers()
  const task = taskFixture({
    id: 'generic-v3',
    task_type: 'daily_process_adapt',
    status: 'succeeded',
    candidate_id: 'cand-generic-v3',
    execution: {
      id: 'exec-generic-v3', generation: 1, ai_config_version: 1,
      personal_revision: 1, contract_version: 2, default_revision: 1, attempt_no: 1,
    },
    input_summary: {
      content_version: 1,
      target_grade: 'middle',
      dependency_hash: 'dep-generic',
    },
  })
  const detail = v3AdaptDetail({
    id: 'cand-generic-v3',
    taskId: 'generic-v3',
    executionId: 'exec-generic-v3',
    process: sourceGroup.process,
    sourceProcess: sourceGroup.process,
  })
  const { state, harness } = await mountEditor({
    routes: {
      'GET /api/daily-plans/by-date': () => jsonResponse(200, plan),
      'GET /api/daily-plans/p1': () => jsonResponse(200, plan),
      'GET /api/daily-plans/p1/ai-candidates/cand-generic-v3': () => jsonResponse(200, detail),
    },
  })
  await settle()
  state.genericAdaptAuto.value = {
    taskId: 'generic-v3',
    planId: 'p1',
    version: 1,
    epoch: state.editEpoch.value,
    content: editor.contentProjection(state.form.value),
    instruction: '请调整',
  }
  await state.onAdaptUpdated(task)
  await settle()
  assert.ok(harness.messages.some((message) => /未达标/.test(message)))
  assert.equal(state.form.value.group_activity.process, sourceGroup.process)
  assert.equal(state.genericAdaptAuto.value, null)
  ok('v3 generic adapt: no_change warns as 未达标 and keeps the draft')
}
async function testReviewedSplitSaveAdoptsEditedSixFields() {
  const { state, previews, adopts, patches, sourceGroup } = await mountReviewedSplitDraft()
  const reviewedProcess = '一、导入\n师：请轻摸纸筒。\n二、探索\n师：观察。\n三、结束'
  state.splitFlow.value = { ...state.splitFlow.value, process: reviewedProcess }
  await settle()
  state.form.value.group_activity.preparation = '3个纸筒，经教师复核'
  state.form.value.morning_talk.topic = '天气变化'
  state.touchEpoch()
  await settle()
  assert.equal(state.dirty.value, true)
  assert.equal(
    state.splitProcessSegments.value.map((segment) => segment.text).join(''),
    reviewedProcess,
    'the one process shows the reviewed text the teacher is about to save',
  )
  const outcome = await state.saveCurrent({ adoptReviewedSplit: true })
  assert.equal(outcome, 'saved')
  assert.equal(previews.length, 1, 'the reviewed split candidate is previewed once')
  assert.deepEqual(
    plain(previews[0].edited_candidate.group_activity),
    { ...sourceGroup, preparation: '3个纸筒，经教师复核', process: reviewedProcess },
    'the full teacher six fields and the displayed reviewed process are adopted',
  )
  assert.deepEqual(plain(previews[0].selected_targets), ['group_activity'])
  assert.equal(previews[0].expected_content_version, 1)
  assert.equal(adopts.length, 1)
  assert.equal(patches.length, 1, 'other edited columns save on top of the adoption')
  assert.equal(patches[0].expected_content_version, 2)
  assert.equal(patches[0].adopted_content.group_activity.preparation, '3个纸筒，经教师复核')
  assert.equal(patches[0].adopted_content.group_activity.process, reviewedProcess)
  assert.equal(patches[0].adopted_content.morning_talk.topic, '天气变化')
  assert.equal(state.plan.value.current_content_version, 3)
  assert.equal(
    state.plan.value.content.split_baseline.group_activity_process,
    sourceGroup.process,
    'the adopted version records the immutable split baseline',
  )
  assert.equal(state.splitFlow.value.applied, true)
  assert.equal(state.form.value.group_activity.preparation, '3个纸筒，经教师复核')
  ok('reviewed split save: teacher six fields → preview/adopt → baseline, then other columns at v2')
}
async function testReviewedSplitSaveOnCleanReviewedDraftCreatesBaseline() {
  const sourceGroup = splitReviewGroup('8个纸筒')
  const teacherGroup = { ...sourceGroup, preparation: '3个纸筒，经教师复核' }
  const server = splitReviewPlan({ version: 2, group: teacherGroup })
  const { state, previews, adopts, patches } = await mountReviewedSplitDraft({
    server,
    sourceGroup,
    draftGroup: teacherGroup,
  })
  assert.equal(state.dirty.value, false, 'the reported v2 already contains the teacher text')
  const outcome = await state.saveCurrent({ adoptReviewedSplit: true })
  assert.equal(outcome, 'saved')
  assert.equal(previews.length, 1, 'an explicit save still adopts the reviewed draft')
  assert.equal(adopts.length, 1)
  assert.equal(patches.length, 0)
  assert.equal(state.plan.value.current_content_version, 3)
  assert.equal(
    state.plan.value.content.split_baseline.group_activity_process,
    sourceGroup.process,
    'the empty v2 baseline is created from the original split candidate',
  )
  ok('reviewed split save: an unchanged teacher-reviewed v2 draft still establishes the split baseline')
}
async function testReviewedSplitSaveOnlyOnExplicitDecision() {
  const implicit = await mountReviewedSplitDraft()
  implicit.state.form.value.group_activity.preparation = '普通预保存修改'
  implicit.state.touchEpoch()
  await settle()
  await implicit.state.saveCurrent()
  assert.equal(implicit.previews.length, 0, 'candidate/history/AI pre-saves never adopt')
  assert.equal(implicit.patches.length, 1, 'the pre-save still preserves the teacher text')

  const cancelled = await mountReviewedSplitDraft()
  cancelled.state.splitFlow.value = { ...cancelled.state.splitFlow.value, cancelled: true }
  cancelled.state.form.value.group_activity.preparation = '取消适龄后的保存'
  cancelled.state.touchEpoch()
  await settle()
  await cancelled.state.saveCurrent({ adoptReviewedSplit: true })
  assert.equal(cancelled.previews.length, 0, 'a cancelled review cannot adopt')
  assert.equal(cancelled.patches.length, 1)

  const historical = await mountReviewedSplitDraft()
  historical.state.splitFlow.value = { ...historical.state.splitFlow.value, historical: true }
  historical.state.form.value.group_activity.preparation = '旧计划修改'
  historical.state.touchEpoch()
  await settle()
  await historical.state.saveCurrent({ adoptReviewedSplit: true })
  assert.equal(historical.previews.length, 0, 'an old/historical flow cannot adopt')
  assert.equal(historical.patches.length, 1)

  const changed = await mountReviewedSplitDraft()
  changed.state.rawLessonPlan.value = '老师改过的原文'
  changed.state.form.value.group_activity.preparation = '原文变化后的修改'
  changed.state.touchEpoch()
  await settle()
  await changed.state.saveCurrent({ adoptReviewedSplit: true })
  assert.equal(changed.previews.length, 0, 'a changed raw lesson is not adopted')
  assert.equal(changed.patches.length, 1)
  ok('reviewed split save: only an explicit, still-bound reviewed draft adopts; cancel/old/raw-change saves plainly')
}
async function testReviewedSplitSaveRetriesWhenTeacherTypesDuringPreview() {
  let first = true
  const mounted = await mountReviewedSplitDraft({
    previewOverride: ({ state }) => {
      if (!first) return null
      first = false
      state.form.value.group_activity.preparation = '教师补充：轻摸纸筒'
      state.touchEpoch()
      return null
    },
  })
  const { state, previews, adopts } = mounted
  state.form.value.group_activity.preparation = '3个纸筒，经教师复核'
  state.touchEpoch()
  await settle()
  await state.saveCurrent({ adoptReviewedSplit: true })
  assert.equal(previews.length, 2, 'a mid-preview edit re-takes the comparison')
  assert.equal(previews[1].edited_candidate.group_activity.preparation, '教师补充：轻摸纸筒')
  assert.equal(adopts.length, 1)
  assert.equal(state.form.value.group_activity.preparation, '教师补充：轻摸纸筒')
  assert.equal(state.splitFlow.value.applied, true)
  ok('reviewed split save: typing during the comparison re-takes it and adopts the newer six fields')
}
async function testReviewedSplitSaveFallsBackWhenCandidateCannotAdopt() {
  for (const [code, blocked] of [
    ['AI_SOURCE_CHANGED', true],
    ['AI_PREVIEW_EXPIRED', false],
  ]) {
    const mounted = await mountReviewedSplitDraft({
      previewOverride: () => apiError(422, code, 'no longer adoptable'),
    })
    mounted.state.form.value.group_activity.preparation = `教师修改-${code}`
    mounted.state.touchEpoch()
    await settle()
    const outcome = await mounted.state.saveCurrent({ adoptReviewedSplit: true })
    assert.equal(outcome, 'saved', `${code}: the teacher text still saves`)
    assert.equal(mounted.previews.length, 1)
    assert.equal(mounted.adopts.length, 0, `${code}: no stale adoption is committed`)
    assert.equal(mounted.patches.length, 1)
    assert.equal(
      mounted.state.form.value.group_activity.preparation,
      `教师修改-${code}`,
      `${code}: the plain save keeps the teacher text`,
    )
    assert.equal(mounted.state.splitFlow.value.adoptionBlocked === true, blocked)
  }
  ok('reviewed split save: changed/expired candidates fall back to a plain save without losing text')
}
async function testReviewedSplitSaveAdoptsAfterPlainAutosave() {
  const { state, previews, adopts, patches } = await mountReviewedSplitDraft()
  state.form.value.group_activity.preparation = '3个纸筒，经教师复核'
  state.touchEpoch()
  await settle()
  const plain = await state.saveCurrent()
  assert.equal(plain, 'saved')
  assert.equal(previews.length, 0)
  assert.equal(patches.length, 1)
  assert.equal(state.plan.value.current_content_version, 2)
  const explicit = await state.saveCurrent({ adoptReviewedSplit: true })
  assert.equal(explicit, 'saved')
  assert.equal(previews.length, 1, 'the explicit save still adopts after a background plain save')
  assert.equal(previews[0].expected_content_version, 2)
  assert.equal(adopts.length, 1)
  assert.equal(patches.length, 1, 'adoption alone satisfies the second save')
  assert.equal(state.plan.value.current_content_version, 3)
  assert.ok(state.plan.value.content.split_baseline?.group_activity_process)
  ok('reviewed split save: a later plain autosave does not prevent the next explicit save from adopting')
}

async function testReviewedProcessReplacesPriorReviewedDraft() {
  const { state, sourceGroup } = await mountReviewedSplitDraft()
  const prior = '一、导入\n师：旧审核稿。\n二、结束'
  const next = '一、导入\n师：新审核稿。\n二、结束'
  state.form.value.group_activity.process = prior
  state.touchEpoch()
  state.splitFlow.value = {
    ...state.splitFlow.value,
    status: 'ready',
    process: next,
    reviewSource: prior,
  }
  await settle()
  assert.equal(
    state.splitProcessSegments.value.map((segment) => segment.text).join(''),
    next,
    'the new review result replaces the prior reviewed draft in the one process',
  )
  assert.ok(state.splitProcessSegments.value.some((segment) => segment.changed))
  assert.equal(state.form.value.group_activity.process, prior, 'the draft is not overwritten')
  state.cancelSplitAdaptInline()
  await settle()
  assert.equal(
    state.form.value.group_activity.process,
    sourceGroup.process,
    'cancel restores the split original process',
  )
  ok('reviewed split: a new revision replaces the prior review copy; cancel restores the original')
}

const tests = [
  testSplitEditFormRoundTrip,
  testOtherEditOmitsEmptyOptionalAndSelectedBoards,
  testAdaptSourceUsesRealProcessField,
  testOtherSourceConfigPresence,
  testTrainerFacingLabels,
  testOtherBoardsAllShownMissingNotSelectable,
  testCalendarWarningObjectRendered,
  testClientUnreadable2xxIsIndeterminate,
  testComparePreviewAndLabels,
  testTaskTriggerSavesBodyFirstThenRegisters,
  testTaskProgressVisibleCollapsibleAndKeptAfterTerminal,
  testExternalReflectionUsesSharedProgressWithoutAnotherSubmit,
  testTaskProgressReadFailureKeepsShownText,
  testTaskProgressWaitingAndGeneratingPhases,
  testTaskHistoryNoCandidateButtonAndInlineSummary,
  testTerminalSuccessHistoryReadsDiagnosticsOnce,
  testTerminalFailureHistoryShowsFailureDiagnostics,
  testTerminalDiagnosticEmptyExpiredAndTruncatedStates,
  testDailyInlineReasoningAbsentAndExpired,
  testTaskRetryClearsStaleDiagnosticText,
  testTaskProgressMismatchedTaskIdIgnored,
  testTaskProgressExecutionChangeReplacesOldText,
  testTaskProgressNewAttemptReplacesOldText,
  testTaskProgressTerminalFailureStopsThinking,
  testTaskProgressNoSnapshotKeepsStableTimer,
  testTaskProgressClaimedAndDispatchingLabels,
  testTaskProgressPendingWithoutExecutionHasTimer,
  testTaskProgressManualRetryPendingHidesOldTerminal,
  testTaskProgressLateOldGetDuringPendingDoesNotRestore,
  testTaskProgressTerminalNeverJumpsBackwards,
  testTaskProgressLateOldAttemptResponseCannotOverwriteNew,
  testTaskFrozenDuringSaveNeverRegisters,
  testTaskDefiniteExecutorRefusalNotPending,
  testTaskResubmitDefiniteRefusalKeepsOldPending,
  testTaskLostCreateKeepsKeyAndQueriesReadOnly,
  testTaskLostCreateReceiptFoundApplies,
  testTaskPendingCreateBlocksRetriggerAndResubmits,
  testTaskPendingActionBlocksReentryAndResubmits,
  testTaskPanelPaginatesLiveTasks,
  testTaskRefreshFullTraversalNoCap,
  testTaskRetryRequiresExplicitAck,
  testTaskFailedRetryExecutesOnOneClick,
  testInlineFailedRetryClickExecutesOnce,
  testTaskActionLostResponseQueriesOnly,
  testTaskActionFrozenAndAllowedGuard,
  testTaskGuidanceStatusAndOpen,
  testAdaptRequiresSavedSplitBaselineAndExplainsRedline,
  testTaskCalendarWarningRenderedAsText,
  testCandidatePreviewSavesFirstThenAdoptUsesViewedToken,
  testCandidatePreviewRejectsLateInputAfterSharedSave,
  testCandidateDomDirtyKeepsCompareAndCancelEnabled,
  testCandidateDomCancelRestoresWithoutBodyWrite,
  testCandidateDomDirtyStillBlocksDialogClose,
  testCandidateDomAdaptEditCanCompare,
  testCandidateDomOtherEditCanCompare,
  testCandidateDomPreviewInFlightBlocksConflicts,
  testCandidateDomInFlightAdoptStillProtected,
  testCandidateDomUnknownAdoptKeepsPendingGuard,
  testCandidateAdoptFailsWhenPreviewSaveFails,
  testCandidateFactChangeAfterPreviewRequiresRepreview,
  testCandidateResubmitPendingAdoptSameKey,
  testCandidateStalePreviewNotRestored,
  testCandidateLoadLateResponseIgnored,
  testCandidateLostAdoptKeepsOriginalEpoch,
  testCandidateLostAdoptUnknownBlocksLeaving,
  testCandidateVersionConflictReleasesPending,
  testCandidateUneditedPreviewCanClose,
  testCandidateSourceChangedIsReadOnly,
  testCandidateAdaptShowsInputSeparately,
  testCandidateTargetChangedKeepsEdit,
  testCandidateOtherActivitiesSelectBoards,
  testSettingsSaveConfigNeverProbesSupplier,
  testSettingsConfigSuccessKeepsNewerInput,
  testSettingsSavingOneGuidanceKeepsOtherDrafts,
  testSettingsShowsAndSavesAllPromptModules,
  testSettingsConflictKeepsDraft,
  testSettingsRequiredFieldPrefilledFromDefault,
  testSettingsPromptLostResponseKeepsSameKey,
  testSettingsAcceptMergesOnlySelectedFields,
  testSettingsRejectKeepsAllGuidance,
  testSettingsSecretNotClearedWhenChangedDuringSave,
  testSettingsConfigPendingUnknownBlocksAndResubmits,
  testSettingsInitialLoadGuard,
  testSettingsClearSecretKeepsLaterInput,
  testSettingsUnmountReleasesDraft,
  testSettingsFrozenBlocksSave,
  testSettingsPromptPackageStatusAndCheck,
  testSettingsPromptPackageRefreshPreservesDirtyGuidance,
  testSettingsPromptPackageRefreshIgnoresLateOlderRead,
  testSettingsPromptPackageCacheFallbackReloadsBuiltin,
  testSettingsPromptPackageUnconfiguredAndFailureKeepState,
  testGameConfigReadPreviewApplyBeforeAfter,
  testGameConfigFrozenBlocksWrites,
  testGameConfigConflictKeepsDraft,
  testGameConfigResubmitAfterUnknownSameKey,
  testGameConfigQuerySuccessReleasesDraft,
  testGameConfigConfirmedIsServerState,
  testGameConfigInitialLoadGuard,
  testSettingsCommittedVersionFeedsFirstGamePreview,
  testSettingsRealMountFailedRefreshRecovers,
  testSettingsRealMountEmitsPerTermTargets,
  testGameConfigKnownCommitStillConflictsOnExternalChange,
  testGameConfigKnownCommitPreservesExistingPreviewBinding,
  testCloseKeepsWaitingWithLiveTasks,
  testCloseProbePagesLiveTasks,
  testCloseProbeErrorIsConservative,
  testCloseUninitializedNoProfileSkipsTaskChoice,
  testCloseLocalProfileRequiredIsNoTasks,
  testCloseChoiceAbortCancelsWithoutAnsweringOldRequest,
  testCloseStopAndExitSendsTaskChoice,
  testLeaveSavesBodyThenBlocksOnCandidateDraft,
  testEditorOpenCandidateSavesDirtyBodyFirst,
  testEditorOpenCandidateBlocksWhenSaveFails,
  testEditorAdoptIgnoresExternalPlanResponse,
  testEditorAdoptAppliesWhenEpochMatches,
  testEditorAdoptKeepsNewInputWhenEpochChanged,
  testUnknownSplitAdaptRetryQueriesWithoutNewRequest,
  testHistoricalSplitCandidateRestoresLinkedAdaptAndSurvivesOtherCandidates,
  testPreAdoptionSplitGeneratedChainOnceAndBound,
  testHistoricalRunningSplitCannotGainAutoChainFromPolling,
  testOtherSectionTriggerCarriesTargetAndInstruction,
  testAiTaskUsesPostSaveVersionAndRejectsLateInput,
  testSplitSourceContinuationCarriesCandidateWithoutSavedBaselineGate,
  testOtherSectionGateKeepsOneLiveTaskPerPlanType,
  testTargetSectionSelectionAndInlineDiff,
  testV3SplitAdaptNoChangeIsIncomplete,
  testV3MergedAdoptionLinksAdaptCandidate,
  testV3MergedAdoptionAlreadySavedReportsNoDuplicateWrite,
  testStageV2MergedAdoptionOmitsNewLink,
  testStageV3MergedValidation422KeepsReview,
  testV3DraftSaveKeepsDraftWithoutSourceLink,
  testV3GenericAdaptNoChangeWarnsAndKeepsDraft,
  testReviewedSplitSaveAdoptsEditedSixFields,
  testReviewedProcessReplacesPriorReviewedDraft,
  testReviewedSplitSaveAdoptsAfterPlainAutosave,
  testReviewedSplitSaveOnCleanReviewedDraftCreatesBaseline,
  testReviewedSplitSaveOnlyOnExplicitDecision,
  testReviewedSplitSaveRetriesWhenTeacherTypesDuringPreview,
  testReviewedSplitSaveFallsBackWhenCandidateCannotAdopt,
]

for (const test of tests) {
  console.log(`- ${test.name}`)
  await test()
  await settle(1)
  for (const harness of liveHarnesses.splice(0)) harness.unmount()
}

console.log(`OK ${passed} D2 W5 component regression checks`)
