/**
 * 2026-11-29 school activity library UI regressions.
 *
 * The real SFC scripts run with Vue reactivity and a controlled same-origin
 * API.  No DOM/WebView2, network, database or real teacher data is involved.
 */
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
let passed = 0
function ok(name) {
  passed += 1
  console.log(`  ok - ${name}`)
}

function jsonResponse(status, body) {
  return { ok: status >= 200 && status < 300, status, json: async () => body }
}

function createSandboxWindow() {
  const listeners = new Map()
  return {
    matchMedia: (query) => ({
      matches: false,
      media: query,
      addEventListener() {},
      removeEventListener() {},
      addListener() {},
      removeListener() {},
    }),
    addEventListener(type, handler) {
      const handlers = listeners.get(type) ?? new Set()
      handlers.add(handler)
      listeners.set(type, handlers)
    },
    removeEventListener(type, handler) {
      listeners.get(type)?.delete(handler)
    },
    listenerCount(type) {
      return listeners.get(type)?.size ?? 0
    },
  }
}

function resolveTsFile(spec, fromFile) {
  const base = path.resolve(path.dirname(fromFile), spec)
  for (const candidate of [base, `${base}.ts`, `${base}.tsx`, path.join(base, 'index.ts')]) {
    if (fs.existsSync(candidate) && fs.statSync(candidate).isFile()) return candidate
  }
  return null
}

class Harness {
  constructor({ fetchImpl, overrides = {} }) {
    this.fetchImpl = fetchImpl
    this.overrides = overrides
    this.moduleCache = new Map()
    this.currentFile = ''
    this.messages = []
    this.window = createSandboxWindow()
    const message = (value) => this.messages.push(String(value))
    message.success = message
    message.warning = message
    message.error = message
    message.info = message
    this.message = message
  }

  loadSfc(relativePath) {
    const file = path.join(d1Dir, 'views', relativePath)
    const source = fs.readFileSync(file, 'utf8')
    const { descriptor, errors } = parse(source, { filename: file })
    assert.deepEqual(errors, [], `${relativePath} parses`)
    const compiled = compileScript(descriptor, {
      id: `library-ui-${path.basename(relativePath)}`,
      inlineTemplate: false,
    }).content
    const template = compileTemplate({
      source: descriptor.template.content,
      filename: file,
      id: `library-ui-${path.basename(relativePath)}`,
      compilerOptions: { mode: 'function', bindingMetadata: compileScript(descriptor, {
        id: `library-ui-${path.basename(relativePath)}`,
        inlineTemplate: false,
      }).bindings },
    })
    assert.deepEqual(template.errors, [], `${relativePath} template compiles`)
    return this.evaluate(compiled, file).default
  }

  evaluate(source, filename) {
    const js = ts.transpileModule(source, {
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2022,
        esModuleInterop: true,
      },
      fileName: filename,
    }).outputText
    const module = { exports: {} }
    const previous = this.currentFile
    this.currentFile = filename
    try {
      vm.runInNewContext(js, this.sandbox(module), { filename })
    } finally {
      this.currentFile = previous
    }
    return module.exports
  }

  sandbox(module) {
    const harness = this
    return {
      module,
      exports: module.exports,
      require: (spec) => harness.require(spec),
      console,
      Date,
      JSON,
      Math,
      Promise,
      Map,
      Set,
      Array,
      Object,
      String,
      Number,
      Boolean,
      URLSearchParams,
      setTimeout,
      clearTimeout,
      fetch: (...args) => harness.fetchImpl(...args),
      encodeURIComponent,
      decodeURIComponent,
      crypto: { randomUUID: () => '00000000-0000-4000-8000-000000000011' },
      window: harness.window,
    }
  }

  require(spec) {
    if (Object.prototype.hasOwnProperty.call(this.overrides, spec)) {
      return this.overrides[spec]
    }
    if (spec === 'vue') return vue
    if (spec === 'element-plus') return { ElMessage: this.message }
    if (spec.endsWith('.vue')) return { __esModule: true, default: {} }
    const file = resolveTsFile(spec, this.currentFile)
    if (!file) throw new Error(`cannot resolve "${spec}" from ${this.currentFile}`)
    if (this.moduleCache.has(file)) return this.moduleCache.get(file)
    const exportsObject = this.evaluate(fs.readFileSync(file, 'utf8'), file)
    this.moduleCache.set(file, exportsObject)
    return exportsObject
  }
}

async function settle(times = 12) {
  for (let i = 0; i < times; i += 1) await Promise.resolve()
  await new Promise((resolve) => setTimeout(resolve, 0))
  await vue.nextTick()
}

async function waitUntil(condition, what) {
  for (let i = 0; i < 500; i += 1) {
    if (condition()) return
    await new Promise((resolve) => setTimeout(resolve, 1))
  }
  throw new Error(`timed out waiting for ${what}`)
}

function router(routes) {
  const calls = []
  const impl = async (url, init = {}) => {
    const method = (init.method || 'GET').toUpperCase()
    const text = String(url)
    const pathOnly = text.split('?')[0]
    const body = init.body ? JSON.parse(init.body) : undefined
    calls.push({ method, url: text, path: pathOnly, body })
    for (const [key, handler] of Object.entries(routes)) {
      const [routeMethod, routePath] = key.split(' ')
      if (routeMethod !== method) continue
      if (routePath.endsWith('*')) {
        if (pathOnly.startsWith(routePath.slice(0, -1))) {
          return typeof handler === 'function' ? handler({ url: text, path: pathOnly, body }) : handler
        }
      } else if (routePath === pathOnly) {
        return typeof handler === 'function' ? handler({ url: text, path: pathOnly, body }) : handler
      }
    }
    return jsonResponse(404, { error: { code: 'NOT_FOUND', message: `no route ${method} ${pathOnly}` } })
  }
  impl.calls = calls
  return impl
}

const GROUP = {
  theme: '科学：会吸的铁',
  objectives: '小明发现磁铁能吸铁。',
  preparation: '磁铁、铁钉。',
  key_points: '观察吸引。',
  difficult_points: '记录发现。',
  process: '1. 猜一猜\n2. 试一试',
}
const TALK = { topic: '天气', questions: '你看到了什么？' }
const SAVED = {
  morning_talk: TALK,
  group_activity: GROUP,
  post_group_games: [
    {
      context_kind: 'area',
      area: '美工区、建构区',
      games: [{ name: '搭桥' }],
      focus_guidance: '美工区',
      objectives: '合作搭建。',
      guidance: '观察连接。',
      support_strategy: '提供材料。',
    },
  ],
  reflection: '不分享的反思',
}
const DETAIL = {
  id: 'act-1',
  version_no: 2,
  title: '园本活动',
  age_band: 'middle',
  summary: '磁铁活动',
  tags: ['科学'],
  author_teacher_id: 't1',
  author_name: '王老师',
  section_codes: ['group_activity', 'post_group_games'],
  updated_at: '2026-11-29T01:00:00',
  snippet: '磁铁',
  teaching_tip: '先让幼儿猜想。',
  sections: [
    {
      section_code: 'group_activity',
      section_title: '集体活动',
      content_schema_version: 1,
      content: {
        ...GROUP,
        theme: '库里的集体活动',
      },
    },
    {
      section_code: 'post_group_games',
      section_title: '活动后游戏',
      content_schema_version: 1,
      content: [
        {
          context_kind: 'area',
          area: '美工区、未知区',
          games: [{ name: '搭桥' }],
          focus_guidance: '美工区',
          objectives: '合作。',
          guidance: '观察。',
          support_strategy: '材料。',
        },
      ],
    },
  ],
}

function setupShare({ dirty = false, mode = 'create', prefill = null, currentGrade = 'middle', savedContent = SAVED, fetchImpl = router({}) } = {}) {
  const harness = new Harness({ fetchImpl })
  const component = harness.loadSfc('LibraryShareDialog.vue')
  const props = vue.reactive({
    open: true,
    mode,
    prefill,
    savedContent,
    planDate: '2026-11-29',
    currentGrade,
    dirty,
    frozen: false,
  })
  const emitted = []
  const state = component.setup(props, {
    expose() {},
    emit: (...args) => emitted.push(args),
  })
  return { harness, props, state, emitted, calls: fetchImpl.calls }
}

async function testSplitModifyRevision() {
  const initialProcess = '拆分原过程第一段\n拆分原过程第二段'
  const revisedProcess = '拆分原过程第一段\n按老师要求：先观察再记录第二段'
  const splitDetail = {
    id: 'split-cand',
    task_id: 'split-task',
    plan_id: 'p1',
    task_type: 'daily_lesson_split',
    available_targets: ['group_activity'],
    adoption_state: 'eligible',
    source: {
      content_version: 1,
      target_grade: 'middle',
      dependency_hash: 'd',
      dependencies: {},
      source_excerpt: { raw_lesson_plan: '原教案保持原值' },
    },
    raw_candidate: {
      group_activity: {
        theme: '自动填入主题',
        objectives: '拆分目标',
        preparation: '拆分准备',
        key_points: '拆分重点',
        difficult_points: '拆分难点',
        process: initialProcess,
      },
    },
    latest_content_version: 1,
  }
  const adaptDetail = {
    id: 'adapt-cand',
    task_id: 'adapt-task',
    plan_id: 'p1',
    task_type: 'daily_process_adapt',
    available_targets: ['process'],
    adoption_state: 'eligible',
    execution_id: 'e-adapt',
    source: {
      content_version: 1,
      target_grade: 'middle',
      dependency_hash: 'd',
      dependencies: { source_split_candidate_id: 'split-cand' },
      source_excerpt: {
        process: initialProcess,
        source_split_candidate_id: 'split-cand',
      },
    },
    raw_candidate: { process: '拆分原过程第一段\n适龄调整后的第二段' },
    latest_content_version: 1,
  }
  const revisedDetail = {
    ...adaptDetail,
    id: 'revised-cand',
    task_id: 'revised-task',
    execution_id: 'e-revised',
    raw_candidate: { process: revisedProcess },
  }
  const captured = []
  const previews = []
  const adoptedGroup = {
    ...splitDetail.raw_candidate.group_activity,
    process: revisedProcess,
  }
  const blankGroup = {
    theme: '', objectives: '', preparation: '', key_points: '',
    difficult_points: '', process: '',
  }
  let serverPlan = planFixture(1, { ...EDITOR_CONTENT, group_activity: blankGroup })
  const fetchImpl = router({
    'GET /api/daily-plans/p1/ai-candidates/split-cand': () => jsonResponse(200, splitDetail),
    'GET /api/daily-plans/p1/ai-candidates/adapt-cand': () => jsonResponse(200, adaptDetail),
    'GET /api/daily-plans/p1/ai-candidates/revised-cand': () => jsonResponse(200, revisedDetail),
    'POST /api/daily-plans/p1/ai-candidates/split-cand/preview-adoption': ({ body }) => {
      previews.push(body)
      return jsonResponse(200, {
        preview_token: 'revised-token',
        expires_at: 'x',
        content_version: serverPlan.current_content_version,
        candidate_id: 'split-cand',
        selected_targets: ['group_activity'],
        before: { group_activity: blankGroup },
        after: { group_activity: adoptedGroup },
        warnings: [],
      })
    },
    'POST /api/daily-plans/p1/ai-candidates/split-cand/adopt': ({ body }) => {
      serverPlan = planFixture(2, {
        ...EDITOR_CONTENT,
        group_activity: adoptedGroup,
      })
      serverPlan.content.split_baseline = {
        group_activity_process: splitDetail.raw_candidate.group_activity.process,
      }
      return jsonResponse(200, {
        changed: true,
        plan_id: 'p1',
        content_id: 'cc2',
        content_version: 2,
        candidate_id: 'split-cand',
        selected_targets: ['group_activity'],
        request_id: body.request_id,
      })
    },
    'GET /api/daily-plans/p1': () => jsonResponse(200, serverPlan),
  })
  const editor = await setupEditor(fetchImpl)
  const { state } = editor
  state.applyPlan(serverPlan)
  await settle()
  state.onAiActionStart('daily_lesson_split')
  await state.onSplitGenerated({
    id: 'split-task',
    plan_id: 'p1',
    task_type: 'daily_lesson_split',
    status: 'succeeded',
    candidate_id: 'split-cand',
    input_summary: { content_version: 1, target_grade: 'middle' },
  })
  // A teacher edit while the adapt task is still running keeps the review
  // open instead of auto-adopting over the newer process.
  state.form.value.group_activity.process = `${initialProcess}\n教师查看时修改`
  await state.onAdaptUpdated({
    id: 'adapt-task',
    plan_id: 'p1',
    task_type: 'daily_process_adapt',
    status: 'succeeded',
    candidate_id: 'adapt-cand',
    input_summary: {
      content_version: 1,
      source_split_candidate_id: 'split-cand',
      source_split_content_version: 1,
    },
    execution: { id: 'e-adapt' },
  })
  await settle()
  assert.equal(state.splitFlow.value.process, '拆分原过程第一段\n适龄调整后的第二段')
  state.form.value.group_activity.process = initialProcess
  await settle()

  state.aiTaskPanelRef.value = {
    continueAfterSplit: async (input, isCurrent) => {
      captured.push(input)
      assert.equal(isCurrent(), true, 'the revised task is still bound to the live split')
      return {
        id: 'revised-task',
        plan_id: 'p1',
        task_type: 'daily_process_adapt',
        status: 'succeeded',
        candidate_id: 'revised-cand',
        input_summary: {
          content_version: 1,
          source_split_candidate_id: 'split-cand',
          source_split_content_version: 1,
        },
        execution: { id: 'e-revised' },
      }
    },
  }
  state.modifySection.value = 'group'
  state.modifyInstruction.value = '先把观察步骤写清楚，再写记录'
  state.submitModifyRequest()
  await settle()

  assert.equal(captured.length, 1, 'one linked revision task is requested')
  assert.equal(captured[0].sourceCandidateId, 'split-cand')
  assert.equal(captured[0].contentVersion, 1)
  assert.equal(captured[0].targetGrade, 'middle')
  assert.equal(
    captured[0].revisionInstruction,
    '先把观察步骤写清楚，再写记录',
  )
  assert.equal(
    fetchImpl.calls.some(
      (call) => call.method === 'POST' && call.path === '/api/local/ai/tasks',
    ),
    false,
    'the Editor delegates task creation to the single AI panel, not a second request',
  )
  assert.equal(state.splitFlow.value.originalProcess, initialProcess)
  assert.equal(state.splitFlow.value.process, revisedProcess)
  assert.equal(state.splitFlow.value.status, 'ready')
  assert.equal(state.splitReviewStale.value, false)
  // The single reading process shows the in-memory reviewed result before the
  // teacher decides; the live draft still holds the original split process.
  assert.equal(state.form.value.group_activity.process, initialProcess)
  assert.equal(
    state.splitProcessSegments.value.map((segment) => segment.text).join(''),
    revisedProcess,
    'the one process shows the pending review result',
  )
  assert.equal(state.splitProcessHasChanges.value, true)

  await state.adoptSplitAdaptInline()
  await settle()
  assert.equal(previews.length, 1)
  assert.equal(
    previews[0].edited_candidate.group_activity.process,
    revisedProcess,
    'acceptance uses the newly revised right-hand result',
  )
  assert.equal(state.splitFlow.value.applied, true)
  // After acceptance the exact revised text is the current process; the frozen
  // original split process stays the comparison base, so only the changed
  // segments are red and the replaced original text is never repeated inline.
  const adoptedSegments = state.splitProcessSegments.value
  assert.equal(adoptedSegments.map((segment) => segment.text).join(''), revisedProcess)
  assert.equal(state.splitProcessHasChanges.value, true)
  assert.ok(adoptedSegments.some((segment) => segment.changed))
  assert.equal(
    adoptedSegments.map((segment) => segment.text).join('').includes('拆分原过程第二段'),
    false,
    'the replaced original line is not repeated inline',
  )

  // The ordinary generic targeted modify remains available once no unsaved
  // split review is active.
  const generic = []
  state.aiTaskPanelRef.value = {
    trigger: async (type, options) => {
      generic.push({ type, options })
    },
  }
  state.splitFlow.value = { ...state.splitFlow.value, applied: false, cancelled: true }
  state.modifySection.value = 'group'
  state.modifyInstruction.value = '泛化修改'
  state.submitModifyRequest()
  await settle()
  assert.equal(generic.length, 1)
  assert.equal(generic[0].type, 'daily_process_adapt')
  assert.equal(generic[0].options.instruction, '泛化修改')

  editor.unmount()
  ok('split modify: linked revision carries the exact instruction, replaces only the right result, accepts, and keeps generic modify')
}

async function testShareCreate() {
  const fetchImpl = router({
    'POST /api/local/collaboration/library/activities': ({ body }) =>
      jsonResponse(200, { ...DETAIL, ...body, version_no: 1, author_teacher_id: 't1' }),
  })
  const { state, emitted, calls } = setupShare({ dirty: false, fetchImpl })
  await settle()
  assert.equal(state.showSavedWarning.value, false)
  assert.equal(state.title.value, '园本活动', 'new share starts neutral, without a date')
  assert.equal(state.title.value.includes('2026-11-29'), false)
  assert.equal(state.ageBand.value, 'middle')
  assert.equal(state.sections.value.length, 5)
  assert.equal(state.enabledSections.value.length, 0, 'a new share starts with nothing selected')
  assert.equal(state.canPublish.value, false)
  // The teacher explicitly selects the sections to publish.
  state.sections.value.forEach((section) => {
    section.enabled = true
  })
  state.onSectionToggle()
  await settle()
  assert.equal(state.enabledSections.value.length, 3, 'empty sections never enter the preview')
  assert.equal(state.title.value, '科学：会吸的铁', 'selection derives only public headings')

  state.redactNamesText.value = '小明'
  state.redactAll()
  const group = state.sections.value.find((item) => item.code === 'group_activity')
  assert.match(group.content.objectives, /某某/)
  assert.equal(group.content.objectives.includes('小明'), false)

  await state.publish()
  await settle()
  assert.equal(calls.length, 1)
  assert.equal(calls[0].method, 'POST')
  assert.equal(calls[0].body.title, '科学：会吸的铁')
  assert.deepEqual(calls[0].body.sections.map((item) => item.section_code), [
    'morning_talk',
    'group_activity',
    'post_group_games',
  ])
  const serialized = JSON.stringify(calls[0].body)
  assert.equal(serialized.includes('reflection'), false)
  assert.equal(serialized.includes('group_id'), false)
  assert.equal(serialized.includes('game_id'), false)
  assert.equal(serialized.includes('不分享的反思'), false)
  assert.equal(serialized.includes('小明'), false)
  assert.deepEqual(emitted.at(-1), ['update:open', false])
  assert.ok(emitted.some((event) => event[0] === 'saved'))
  ok('share: saved content only, editable/redacted typed subset, no ids/reflection, POST')
}

async function testShareDirtyAndUpdate() {
  const { state, emitted } = setupShare({ dirty: true })
  await settle()
  assert.equal(state.showSavedWarning.value, true)
  state.useSaved()
  await settle()
  assert.equal(state.showSavedWarning.value, false)
  state.backToEdit()
  assert.deepEqual(emitted.at(-1), ['update:open', false])

  const updates = []
  const fetchImpl = router({
    'PUT /api/local/collaboration/library/activities/act-1': ({ body }) => {
      updates.push(body)
      return jsonResponse(200, { ...DETAIL, ...body, version_no: 3 })
    },
  })
  const updatePrefill = { ...DETAIL, title: '已发表标题' }
  const update = setupShare({ mode: 'update', prefill: updatePrefill, fetchImpl })
  await settle()
  assert.equal(update.state.title.value, '已发表标题')
  assert.equal(update.state.ageBand.value, 'middle')
  assert.equal(
    update.state.enabledSections.value.map((item) => item.code).sort().join(','),
    'group_activity,post_group_games',
  )
  await update.state.publish()
  assert.equal(updates.length, 1)
  assert.equal(updates[0].expected_version_no, 2)
  assert.equal(updates[0].title, '已发表标题')
  ok('share: dirty warning/return, update prefill and expected_version_no PUT')
}

function browserRoutes(overrides = {}) {
  const route = {
    'GET /api/local/collaboration/status': () =>
      jsonResponse(200, {
        configured: true,
        connected: true,
        teacher: {
          teacher_id: 't1',
          display_name: '王老师',
          school_id: 's1',
          school_name: '示范幼儿园',
        },
        message: null,
      }),
    'GET /api/local/config/class-games': () =>
      jsonResponse(200, {
        change: {
          locations: [
            { kind: 'area', name: '美工区', guidance: null },
            { kind: 'area', name: '建构区', guidance: null },
            { kind: 'outdoor', name: '沙水池', guidance: null },
          ],
        },
      }),
    'GET /api/local/collaboration/library/activities': () =>
      jsonResponse(200, { items: [DETAIL], total: 1 }),
    'GET /api/local/collaboration/library/activities/act-1': ({ url }) => {
      const version = Number(new URL(url, 'http://x').searchParams.get('version_no'))
      return jsonResponse(200, { ...DETAIL, version_no: version })
    },
    'POST /api/local/collaboration/library/activities/act-1/withdraw': () =>
      jsonResponse(200, { withdrawn: true }),
    ...overrides,
  }
  return route
}

function setupBrowser({ routes = browserRoutes(), initialSection = 'group_activity', currentContent = SAVED, currentGrade = 'middle' } = {}) {
  const fetchImpl = router(routes)
  const harness = new Harness({ fetchImpl })
  const component = harness.loadSfc('LibraryBrowserDialog.vue')
  const props = vue.reactive({
    open: true,
    initialSection,
    currentGrade,
    currentContent,
    frozen: false,
  })
  const emitted = []
  const state = component.setup(props, {
    expose() {},
    emit: (...args) => emitted.push(args),
  })
  return { state, emitted, calls: fetchImpl.calls, props }
}

const EDITOR_CONTENT = {
  ...SAVED,
  morning_games: [
    {
      group_id: 'mg1',
      group_kind: 'collective',
      games: [{ game_id: 'gm1', name: '旧游戏' }],
      focus_guidance: '旧重点',
      shared_objectives: '旧目标',
      guidance_points: '旧要点',
    },
  ],
  morning_talk: { topic: '旧话题', questions: '旧问题' },
}

const SPARSE_CONTENT = {
  morning_games: [
    {
      group_id: 'sparse-mg1',
      group_kind: 'collective',
      games: [{ game_id: 'sparse-g1', name: '旧集体游戏' }],
      shared_objectives: '旧集体目标',
      focus_guidance: '旧集体指导',
    },
    {
      group_id: 'sparse-mg2',
      group_kind: 'free_choice',
      games: [{ game_id: 'sparse-g2', name: '旧自选游戏' }],
      guidance_points: '旧自选要点',
    },
  ],
  group_activity: {
    theme: '旧主题',
    objectives: '旧目标',
    preparation: '旧准备',
    key_points: '旧重点',
    difficult_points: '旧难点',
    process: '旧过程',
  },
  post_group_games: [
    {
      group_id: 'sparse-pg1',
      context_kind: 'area',
      area: '美工区',
      games: [{ game_id: 'sparse-pgg1', name: '旧后游戏' }],
      objectives: '旧后目标',
    },
  ],
  afternoon_outdoor: {
    group_id: 'sparse-ag1',
    area: '操场',
    games: [{ game_id: 'sparse-agg1', name: '旧户外游戏' }],
    observation_focus: '旧观察',
  },
  reflection: '旧反思',
}

function planFixture(version = 1, adopted = EDITOR_CONTENT) {
  return {
    id: 'p1',
    class_id: 'c1',
    term_id: 't1',
    plan_date: '2026-11-29',
    week_number: 1,
    weekday: 6,
    calendar_revision_id: 'r1',
    creator_id: 'u1',
    creator_display_name: '王老师',
    current_content_id: 'cc1',
    current_content_version: version,
    content: {
      id: 'cc1',
      version,
      raw_lesson_plan: '原教案保持原值',
      split_baseline: null,
      adopted_content: JSON.parse(JSON.stringify(adopted)),
      editor_id: 'u1',
      created_at: 'x',
    },
    school_name: '示范幼儿园',
    class_name: '中一班',
    grade: 'middle',
    created_at: 'x',
    updated_at: 'x',
  }
}

async function setupEditor(fetchImpl) {
  const harness = new Harness({ fetchImpl })
  const component = harness.loadSfc('EditorView.vue')
  const props = vue.reactive({
    context: {
      status: 'ready',
      profile: { id: 'u1', display_name: '王老师' },
      school_name: '示范幼儿园',
      class: { id: 'c1', name: '中一班', grade: 'middle' },
      term: { id: 't1', name: '秋季学期', start_date: '2026-09-01', end_date: '2027-01-31' },
      calendar_revision: { id: 'r1', revision_no: 1 },
      config_version: 3,
      as_of_date: '2026-11-29',
      terms: [],
    },
    planDate: '2026-11-29',
    initialMode: 'open',
    frozen: false,
  })
  const emitted = []
  const { state, unmount } = mountSetup(component, props, {
    expose: () => {},
    emit: (...args) => emitted.push(args),
  })
  assert.ok(harness.window.__d1Editor, 'EditorView onMounted publishes the editor hook')
  assert.equal(harness.window.listenerCount('resize'), 1, 'EditorView onMounted listens for resize')
  assert.equal(harness.window.listenerCount('kgm-request-undo'), 1, 'EditorView onMounted listens for undo')
  await settle()
  return {
    state,
    props,
    emitted,
    unmount() {
      const emittedBeforeUnmount = emitted.length
      unmount()
      assert.equal(harness.window.__d1Editor, undefined, 'EditorView unmount removes the test hook')
      assert.equal(harness.window.listenerCount('resize'), 0, 'EditorView unmount removes the resize listener')
      assert.equal(harness.window.listenerCount('kgm-request-undo'), 0, 'EditorView unmount removes the undo listener')
      assert.deepEqual(emitted.slice(emittedBeforeUnmount), [['register-editor', null]])
    },
  }
}

async function testEditorApplyAndSourcePayload() {
  const patches = []
  let patchVersion = 1
  const fetchImpl = router({
    'PATCH /api/daily-plans/p1': ({ body }) => {
      patches.push(body)
      patchVersion += 1
      const next = planFixture(patchVersion, body.adopted_content)
      next.content.raw_lesson_plan = body.raw_lesson_plan
      return jsonResponse(200, next)
    },
  })
  const editor = await setupEditor(fetchImpl)
  const { state } = editor
  state.applyPlan(planFixture())
  await settle()
  state.applyLibraryToDraft({
    activity_id: 'act-1',
    version_no: 2,
    title: '园本活动',
    sections: [
      {
        section_code: 'morning_talk',
        content: { topic: '库话题', questions: '库问题' },
      },
      {
        section_code: 'group_activity',
        content: {
          theme: '库活动',
          objectives: '库目标',
          preparation: '',
          key_points: '',
          difficult_points: '',
          process: '库过程',
        },
      },
    ],
    replace: { morning_talk: true },
    warnings: [],
  })
  await settle()
  assert.equal(state.form.value.morning_talk.topic, '库话题')
  assert.equal(state.form.value.group_activity.theme, '科学：会吸的铁', 'non-replaced section stays')
  assert.equal(state.form.value.morning_games[0].group_id, 'mg1', 'other row id preserved')
  assert.equal(state.form.value.morning_games[0].games[0].game_id, 'gm1')
  assert.equal(state.rawLessonPlan.value, '原教案保持原值')
  assert.equal(state.form.value.reflection, '不分享的反思')
  assert.equal(await state.saveCurrent(), 'saved')
  assert.equal(patches.length, 1)
  assert.deepEqual(patches[0].activity_sources, {
    morning_talk: { activity_id: 'act-1', version_no: 2 },
  })
  assert.equal(patches[0].adopted_content.group_activity.theme, '科学：会吸的铁')
  assert.equal(patches[0].raw_lesson_plan, '原教案保持原值')

  // Explicitly replacing identical text from another activity is a real
  // provenance change: it must be dirty and saveable even though the public
  // content projection is byte-identical.
  const identical = JSON.parse(JSON.stringify(state.form.value.group_activity))
  state.applyLibraryToDraft({
    activity_id: 'act-3',
    version_no: 7,
    title: '另一条相同文字的活动',
    sections: [{ section_code: 'group_activity', content: identical }],
    replace: { group_activity: true },
    warnings: [],
  })
  await settle()
  assert.equal(state.dirty.value, true, 'provenance-only replacement is advertised as unsaved')
  assert.equal(await state.saveCurrent(), 'saved')
  assert.equal(patches.length, 2)
  assert.deepEqual(patches[1].activity_sources, {
    group_activity: { activity_id: 'act-3', version_no: 7 },
  })
  assert.deepEqual(patches[1].adopted_content.group_activity, identical)

  // A late/rebased save clears the sources it actually submitted but keeps a
  // surviving pending source for a different edit.
  state.applyLibraryToDraft({
    activity_id: 'act-4',
    version_no: 1,
    title: '晨谈来源',
    sections: [
      {
        section_code: 'morning_talk',
        content: { topic: '来源话题', questions: '来源问题' },
      },
    ],
    replace: { morning_talk: true },
    warnings: [],
  })
  state.applyLibraryToDraft({
    activity_id: 'act-5',
    version_no: 1,
    title: '集体来源',
    sections: [
      {
        section_code: 'group_activity',
        content: {
          ...identical,
          theme: '另一个集体活动',
        },
      },
    ],
    replace: { group_activity: true },
    warnings: [],
  })
  await settle()
  state.applyServerBaselineKeepingInput(planFixture(4, state.form.value.adopted_content), {
    morning_talk: { activity_id: 'act-4', version_no: 1 },
  })
  assert.deepEqual(
    JSON.parse(JSON.stringify(state.pendingActivitySources())),
    {
      group_activity: { activity_id: 'act-5', version_no: 1 },
    },
  )

  const posts = []
  const createFetch = router({
    'POST /api/daily-plans': ({ body }) => {
      posts.push(body)
      return jsonResponse(201, planFixture(1, body.adopted_content))
    },
  })
  const draft = await setupEditor(createFetch)
  draft.state.startDraft()
  draft.state.applyLibraryToDraft({
    activity_id: 'act-2',
    version_no: 5,
    title: '新活动',
    sections: [
      {
        section_code: 'group_activity',
        content: {
          theme: '新库活动',
          objectives: '新目标',
          preparation: '新材料',
          key_points: '',
          difficult_points: '',
          process: '新过程',
        },
      },
    ],
    replace: {},
    warnings: [],
  })
  await settle()
  assert.equal(await draft.state.saveCurrent(), 'saved')
  assert.equal(posts.length, 1)
  assert.deepEqual(posts[0].activity_sources, {
    group_activity: { activity_id: 'act-2', version_no: 5 },
  })
  editor.unmount()
  draft.unmount()
  ok('editor: per-section preserve/apply, row ids and raw stay, save/create carry activity_sources')
}

async function testBrowserSearchDetailApply() {
  const { state, emitted, calls } = setupBrowser()
  await waitUntil(() => state.results.value.length === 1, 'library search')
  assert.equal(state.sectionFilter.value, 'group_activity')
  assert.equal(state.ageBand.value, 'middle')
  assert.equal(calls[0].method, 'GET')
  const search = calls.find((call) => call.path.endsWith('/library/activities'))
  assert.match(search.url, /age_band=middle/)
  assert.match(search.url, /section_code=group_activity/)

  await state.openDetail(state.results.value[0])
  await settle()
  assert.equal(state.detail.value.id, 'act-1')
  assert.deepEqual([...state.selectedSections.value], ['group_activity'])
  assert.equal(state.currentHas('group_activity'), true)
  assert.equal(state.canApply.value, false, 'existing content is preserved by default')
  assert.match(state.blockedReason.value, /默认保留/)
  assert.match(state.detailPlain('post_group_games'), /美工区/)
  assert.equal(
    state.facilityWarnings.value.post_group_games.length,
    1,
    'unknown facility is reported',
  )

  state.setReplace('group_activity', true)
  await settle()
  assert.equal(state.canApply.value, true)
  state.applyToDraft()
  const applied = emitted.find((event) => event[0] === 'apply')
  assert.ok(applied)
  assert.equal(applied[1].activity_id, 'act-1')
  assert.equal(applied[1].version_no, 2)
  assert.deepEqual(applied[1].sections.map((item) => item.section_code), ['group_activity'])
  assert.equal(applied[1].replace.group_activity, true)
  assert.equal('group_id' in applied[1].sections[0].content, false)

  // Changing the facility selection is reflected in the applied content.
  state.toggleSelected('post_group_games', true)
  state.setReplace('post_group_games', true)
  state.setChoiceNames('post_group_games', 0, ['美工区'])
  await settle()
  state.applyToDraft()
  const second = emitted.filter((event) => event[0] === 'apply').at(-1)
  assert.equal(second[1].sections.find((item) => item.section_code === 'post_group_games').content[0].area, '美工区')
  ok('browser: default grade/section, detail version, preserve-by-default, explicit replace, facility reselect')
}

async function testBrowserStaleFailureUpdateWithdraw() {
  const staleRoutes = browserRoutes({
    'GET /api/local/collaboration/library/activities/act-1': () =>
      jsonResponse(200, { ...DETAIL, version_no: 99 }),
  })
  const stale = setupBrowser({ routes: staleRoutes })
  await waitUntil(() => stale.state.results.value.length === 1, 'stale search')
  await stale.state.openDetail(stale.state.results.value[0])
  await settle()
  assert.equal(stale.state.detail.value, null)
  assert.match(stale.state.detailError.value, /版本已变化/)
  assert.equal(stale.emitted.some((event) => event[0] === 'apply'), false)

  let failSearch = false
  const failRoutes = browserRoutes({
    'GET /api/local/collaboration/library/activities': () => {
      if (failSearch) throw new Error('network down')
      return jsonResponse(200, { items: [DETAIL], total: 1 })
    },
  })
  const failing = setupBrowser({ routes: failRoutes })
  await waitUntil(() => failing.state.results.value.length === 1, 'initial search')
  failSearch = true
  await failing.state.runSearch()
  assert.match(failing.state.errorText.value, /网络请求异常/)
  assert.equal(failing.state.results.value.length, 1, 'query failure keeps the existing result list')

  const { state, emitted, calls } = setupBrowser()
  await waitUntil(() => state.results.value.length === 1, 'own search')
  await state.openDetail(state.results.value[0])
  await settle()
  assert.equal(state.isOwnActivity.value, true)
  state.requestUpdate()
  assert.equal(emitted.find((event) => event[0] === 'request-update')[1].id, 'act-1')
  state.withdrawConfirm.value = true
  await state.withdraw()
  assert.ok(calls.some((call) => call.method === 'POST' && call.path.endsWith('/act-1/withdraw')))
  assert.equal(state.detail.value, null)
  ok('browser: stale detail rejected, search failure keeps scene, own update/withdraw paths')
}

async function testDisconnectedAndEditorEntryPoints() {
  const routes = browserRoutes({
    'GET /api/local/collaboration/status': () =>
      jsonResponse(200, {
        configured: true,
        connected: false,
        teacher: null,
        message: '请先连接在线协作',
      }),
  })
  const { state, calls } = setupBrowser({ routes })
  await waitUntil(() => state.statusError.value !== '', 'disconnected status')
  assert.match(state.statusError.value, /请先连接/)
  assert.equal(
    calls.some((call) => call.path.endsWith('/library/activities')),
    false,
    'no library query is attempted while disconnected',
  )

  // Real EditorView wiring: one entry per shareable section plus the document
  // head, and the two dialogs are mounted.
  const editorFile = path.join(d1Dir, 'views', 'EditorView.vue')
  const editorSource = fs.readFileSync(editorFile, 'utf8')
  for (const [layout, code] of [
    ['morning', 'morning_games'],
    ['talk', 'morning_talk'],
    ['group', 'group_activity'],
    ['post', 'post_group_games'],
    ['afternoon', 'afternoon_outdoor'],
  ]) {
    assert.match(editorSource, new RegExp(`data-d1="library-find-${layout}"[\\s\\S]{0,120}openLibraryBrowser\\('${layout}'\\)`))
    assert.match(editorSource, new RegExp(code))
  }
  assert.match(editorSource, /data-d1="open-library-browse"/)
  assert.match(editorSource, /data-d1="open-library-share"/)
  assert.match(editorSource, /<LibraryShareDialog/)
  assert.match(editorSource, /<LibraryBrowserDialog/)
  assert.match(editorSource, /activity_sources/)
  ok('entry points: all five section entries, document browse/share and both dialogs wired')
}

function listItem(id, title) {
  return {
    id,
    version_no: 1,
    title,
    age_band: 'middle',
    summary: null,
    tags: [],
    author_teacher_id: 't1',
    author_name: '王老师',
    section_codes: ['group_activity'],
    updated_at: '2026-11-29T01:00:00',
    snippet: '',
  }
}

async function testBrowserLoadMoreAndRace() {
  const items = [listItem('act-1', '一'), listItem('act-2', '二'), listItem('act-3', '三')]
  const calls = []
  const routes = browserRoutes({
    'GET /api/local/collaboration/library/activities': ({ url }) => {
      const parsed = new URL(url, 'http://x')
      const offset = Number(parsed.searchParams.get('offset'))
      const limit = Number(parsed.searchParams.get('limit'))
      calls.push({
        offset,
        limit,
        age_band: parsed.searchParams.get('age_band'),
        section_code: parsed.searchParams.get('section_code'),
      })
      return jsonResponse(200, {
        items: items.slice(offset, offset + 1),
        total: items.length,
      })
    },
  })
  const { state } = setupBrowser({ routes })
  await waitUntil(() => state.results.value.length === 1, 'first page')
  assert.equal(state.canLoadMore.value, true)
  await state.loadMore()
  await settle()
  assert.equal(state.results.value.length, 2)
  assert.deepEqual(calls[1], {
    offset: 1,
    limit: 20,
    age_band: 'middle',
    section_code: 'group_activity',
  })
  await state.loadMore()
  await settle()
  assert.equal(state.results.value.length, 3, 'all results remain reachable')
  assert.equal(state.canLoadMore.value, false)

  // A late load-more response cannot append after a new search started.
  let releasePage2 = null
  const page2 = new Promise((resolve) => {
    releasePage2 = resolve
  })
  let searchCount = 0
  const raceRoutes = browserRoutes({
    'GET /api/local/collaboration/library/activities': ({ url }) => {
      const parsed = new URL(url, 'http://x')
      const offset = Number(parsed.searchParams.get('offset'))
      if (offset === 0) {
        searchCount += 1
        return jsonResponse(200, {
          items: [searchCount === 1 ? listItem('old-1', '旧一') : listItem('new-1', '新一')],
          total: searchCount === 1 ? 2 : 1,
        })
      }
      return page2
    },
  })
  const race = setupBrowser({ routes: raceRoutes })
  await waitUntil(() => race.state.results.value.length === 1, 'race first page')
  const pending = race.state.loadMore()
  await settle(4)
  await race.state.runSearch()
  releasePage2(jsonResponse(200, { items: [listItem('old-2', '旧二')], total: 2 }))
  await pending
  await settle()
  assert.deepEqual(
    race.state.results.value.map((item) => item.id),
    ['new-1'],
    'a stale next-page response never mixes into a new search',
  )
  ok('browser paging: load-more keeps the captured search, reaches all pages and ignores stale pages')
}

async function testGradeDefaultsForNewDrafts() {
  const share = setupShare({ currentGrade: 'large' })
  await settle()
  assert.equal(share.state.ageBand.value, 'large', 'new share defaults to the class grade')
  assert.equal(share.state.enabledSections.value.length, 0)

  const calls = []
  const routes = browserRoutes({
    'GET /api/local/collaboration/library/activities': ({ url }) => {
      calls.push(url)
      return jsonResponse(200, { items: [], total: 0 })
    },
  })
  const browser = setupBrowser({
    routes,
    initialSection: null,
    currentGrade: 'small',
  })
  await waitUntil(() => browser.state.searched.value, 'small-grade search')
  assert.equal(browser.state.ageBand.value, 'small')
  assert.match(calls[0], /age_band=small/)
  assert.doesNotMatch(calls[0], /section_code=/)
  const editorFile = path.join(d1Dir, 'views', 'EditorView.vue')
  const source = fs.readFileSync(editorFile, 'utf8')
  assert.match(source, /const classGrade = computed<Grade>\(/)
  assert.match(source, /props\.context\.class\?\.grade/)
  assert.match(source, /:current-grade="classGrade"/)

  const editor = await setupEditor(router({}))
  editor.props.context.class.grade = 'large'
  editor.state.startDraft()
  await settle()
  assert.equal(editor.state.classGrade.value, 'large')
  editor.state.openLibraryBrowser('group')
  assert.equal(editor.state.libraryBrowserOpen.value, true)
  assert.equal(editor.state.libraryInitialSection.value, 'group_activity')
  editor.unmount()
  ok('grades: new unsaved plans use the class grade for share and browse defaults')
}

async function testConflictKeepsPendingSources() {
  const patches = []
  let attempt = 0
  const fetchImpl = router({
    'GET /api/daily-plans/p1': () => jsonResponse(200, planFixture(2)),
    'PATCH /api/daily-plans/p1': ({ body }) => {
      patches.push(body)
      attempt += 1
      if (attempt === 1) {
        return jsonResponse(409, {
          error: { code: 'VERSION_CONFLICT', message: '版本冲突' },
        })
      }
      const next = planFixture(3, body.adopted_content)
      next.content.raw_lesson_plan = body.raw_lesson_plan
      return jsonResponse(200, next)
    },
  })
  const editor = await setupEditor(fetchImpl)
  const { state } = editor
  state.applyPlan(planFixture(1))
  await settle()
  state.applyLibraryToDraft({
    activity_id: 'act-conflict',
    version_no: 4,
    title: '冲突来源',
    sections: [
      {
        section_code: 'morning_talk',
        content: { topic: '冲突话题', questions: '冲突问题' },
      },
    ],
    replace: { morning_talk: true },
    warnings: [],
  })
  await settle()
  assert.equal(await state.saveCurrent(), 'conflict')
  assert.equal(state.conflict.value.server.current_content_version, 2)
  assert.deepEqual(
    JSON.parse(JSON.stringify(state.pendingActivitySources())),
    { morning_talk: { activity_id: 'act-conflict', version_no: 4 } },
    'a conflict keeps the pending provenance for explicit resubmission',
  )
  await state.resubmitWithLatest()
  assert.equal(patches.length, 2)
  assert.equal(patches[1].expected_content_version, 2)
  assert.deepEqual(patches[1].activity_sources, {
    morning_talk: { activity_id: 'act-conflict', version_no: 4 },
  })
  assert.deepEqual(
    JSON.parse(JSON.stringify(state.pendingActivitySources())),
    {},
    'a successful resubmission clears the sources that are now saved',
  )
  editor.unmount()
  ok('conflict: pending library sources survive refresh and resubmission with the correct version')
}

async function testSparseUntouchedSectionsSurviveLibrarySave() {
  const patches = []
  let patchVersion = 1
  const fetchImpl = router({
    'PATCH /api/daily-plans/p1': ({ body }) => {
      patches.push(body)
      patchVersion += 1
      const next = planFixture(patchVersion, body.adopted_content)
      next.content.raw_lesson_plan = body.raw_lesson_plan
      return jsonResponse(200, next)
    },
  })
  const editor = await setupEditor(fetchImpl)
  const { state } = editor
  state.applyPlan(planFixture(1, SPARSE_CONTENT))
  await settle()
  // A real edit predating the library lookup (and then explicitly replaced).
  state.form.value.group_activity.preparation = '改前准备'
  await settle()
  state.applyLibraryToDraft({
    activity_id: 'act-sparse',
    version_no: 3,
    title: '园本带入',
    sections: [
      {
        section_code: 'morning_talk',
        content: { topic: '库话题', questions: '库问题' },
      },
      {
        section_code: 'group_activity',
        content: {
          theme: '库集体活动',
          objectives: '库目标',
          preparation: '库准备',
          key_points: '库重点',
          difficult_points: '库难点',
          process: '库过程',
        },
      },
    ],
    replace: { group_activity: true },
    warnings: [],
  })
  await settle()
  assert.equal(state.form.value.group_activity.preparation, '库准备')
  assert.equal(await state.saveCurrent(), 'saved')
  assert.equal(patches.length, 1)
  const saved = patches[0].adopted_content
  // Exact old sparse subtrees and all group/game ids survive untouched.
  assert.deepEqual(saved.morning_games, SPARSE_CONTENT.morning_games)
  assert.deepEqual(saved.post_group_games, SPARSE_CONTENT.post_group_games)
  assert.deepEqual(saved.afternoon_outdoor, SPARSE_CONTENT.afternoon_outdoor)
  assert.deepEqual(saved.morning_talk, { topic: '库话题', questions: '库问题' })
  assert.equal(saved.group_activity.preparation, '库准备')
  assert.equal(saved.group_activity.theme, '库集体活动')
  assert.equal(saved.reflection, '旧反思')
  assert.equal(patches[0].raw_lesson_plan, '原教案保持原值')
  assert.deepEqual(patches[0].activity_sources, {
    morning_talk: { activity_id: 'act-sparse', version_no: 3 },
    group_activity: { activity_id: 'act-sparse', version_no: 3 },
  })
  assert.equal(
    Object.prototype.hasOwnProperty.call(saved.morning_games[0], 'guidance_points'),
    false,
    'untouched sparse morning group keeps its missing field',
  )
  assert.equal(
    Object.prototype.hasOwnProperty.call(saved.morning_games[1], 'focus_guidance'),
    false,
  )

  const posts = []
  const createFetch = router({
    'POST /api/daily-plans': ({ body }) => {
      posts.push(body)
      return jsonResponse(201, planFixture(1, body.adopted_content))
    },
  })
  const draft = await setupEditor(createFetch)
  draft.state.startDraft()
  draft.state.applyLibraryToDraft({
    activity_id: 'act-new',
    version_no: 2,
    title: '新计划带入',
    sections: [
      {
        section_code: 'morning_talk',
        content: { topic: '新话题', questions: '新问题' },
      },
      {
        section_code: 'group_activity',
        content: {
          theme: '新集体活动',
          objectives: '新目标',
          preparation: '新准备',
          key_points: '',
          difficult_points: '',
          process: '新过程',
        },
      },
    ],
    replace: {},
    warnings: [],
  })
  await settle()
  assert.equal(await draft.state.saveCurrent(), 'saved')
  assert.equal(posts.length, 1)
  assert.deepEqual(posts[0].adopted_content.morning_talk, {
    topic: '新话题',
    questions: '新问题',
  })
  assert.equal(posts[0].adopted_content.group_activity.theme, '新集体活动')
  assert.equal('morning_games' in posts[0].adopted_content, false)
  assert.deepEqual(posts[0].activity_sources, {
    morning_talk: { activity_id: 'act-new', version_no: 2 },
    group_activity: { activity_id: 'act-new', version_no: 2 },
  })
  editor.unmount()
  draft.unmount()
  ok('sparse plan: untouched subsections/IDs stay byte-exact; imports and one explicit replace save; new draft works')
}

async function testPredatedEditsAndClearsSurviveLibrarySave() {
  const patches = []
  const fetchImpl = router({
    'PATCH /api/daily-plans/p1': ({ body }) => {
      patches.push(body)
      const next = planFixture(2, body.adopted_content)
      next.content.raw_lesson_plan = body.raw_lesson_plan
      return jsonResponse(200, next)
    },
  })
  const editor = await setupEditor(fetchImpl)
  const { state } = editor
  state.applyPlan(planFixture(1, SPARSE_CONTENT))
  await settle()
  // These edits predate opening/finding the library and are not imported.
  state.form.value.afternoon_outdoor.observation_focus = '改前观察'
  state.form.value.post_group_games[0].objectives = ''
  await settle()
  state.applyLibraryToDraft({
    activity_id: 'act-predated',
    version_no: 1,
    title: '晨谈',
    sections: [
      {
        section_code: 'morning_talk',
        content: { topic: '库话题', questions: '库问题' },
      },
    ],
    replace: {},
    warnings: [],
  })
  await settle()
  assert.equal(await state.saveCurrent(), 'saved')
  const saved = patches[0].adopted_content
  assert.deepEqual(saved.morning_games, SPARSE_CONTENT.morning_games)
  assert.equal(saved.afternoon_outdoor.observation_focus, '改前观察')
  assert.equal(saved.afternoon_outdoor.group_id, 'sparse-ag1')
  assert.equal(saved.post_group_games[0].objectives, '')
  assert.equal(saved.post_group_games[0].group_id, 'sparse-pg1')
  assert.deepEqual(saved.morning_talk, { topic: '库话题', questions: '库问题' })
  assert.deepEqual(patches[0].activity_sources, {
    morning_talk: { activity_id: 'act-predated', version_no: 1 },
  })
  editor.unmount()
  ok('sparse plan: edits and explicit clears made before lookup stay live; untouched sections remain exact')
}

async function testShareTitlePrivacy() {
  const content = {
    group_activity: {
      theme: '不勾选的私密主题',
      objectives: '私密目标',
    },
    afternoon_outdoor: {
      area: '操场',
      games: [{ name: '户外游戏' }],
    },
  }
  const { state } = setupShare({ savedContent: content })
  await settle()
  assert.equal(state.title.value, '园本活动')
  assert.equal(state.title.value.includes('2026-11-29'), false)
  const afternoon = state.sections.value.find(
    (section) => section.code === 'afternoon_outdoor',
  )
  afternoon.enabled = true
  state.onSectionToggle()
  await settle()
  assert.equal(state.title.value, '户外游戏')
  assert.equal(state.title.value.includes('私密'), false)
  assert.equal(state.title.value.includes('2026-11-29'), false)

  state.title.value = '教师自己写的标题'
  state.onTitleInput()
  const group = state.sections.value.find((section) => section.code === 'group_activity')
  group.enabled = true
  state.onSectionToggle()
  await settle()
  assert.equal(state.title.value, '教师自己写的标题')

  const updatePrefill = {
    ...DETAIL,
    title: '已发表的标题',
    sections: DETAIL.sections,
  }
  const update = setupShare({ mode: 'update', prefill: updatePrefill })
  await settle()
  const talk = update.state.sections.value.find((section) => section.code === 'morning_talk')
  if (talk) {
    talk.enabled = true
    update.state.onSectionToggle()
  }
  assert.equal(update.state.title.value, '已发表的标题')
  ok('share title: no local date/private unchecked column; selected-only suggestion; manual and published titles retained')
}

async function testSplitAutofillAndAdaptComparison() {
  const splitDetail = {
    id: 'split-cand',
    task_id: 'split-task',
    plan_id: 'p1',
    task_type: 'daily_lesson_split',
    available_targets: ['group_activity'],
    adoption_state: 'eligible',
    source: {
      content_version: 1,
      target_grade: 'middle',
      dependency_hash: 'd',
      dependencies: {},
      source_excerpt: { raw_lesson_plan: '原教案' },
    },
    raw_candidate: {
      group_activity: {
        theme: '自动填入主题',
        objectives: '拆分目标',
        preparation: '拆分准备',
        key_points: '拆分重点',
        difficult_points: '拆分难点',
        process: '拆分原过程第一段\n拆分原过程第二段',
      },
    },
    latest_content_version: 1,
  }
  const adaptDetail = {
    id: 'adapt-cand',
    task_id: 'adapt-task',
    plan_id: 'p1',
    task_type: 'daily_process_adapt',
    available_targets: ['process'],
    adoption_state: 'eligible',
    execution_id: 'e-adapt',
    source: {
      content_version: 1,
      target_grade: 'middle',
      dependency_hash: 'd',
      dependencies: { source_split_candidate_id: 'split-cand' },
      source_excerpt: {
        process: '拆分原过程第一段\n拆分原过程第二段',
        source_split_candidate_id: 'split-cand',
      },
    },
    raw_candidate: { process: '拆分原过程第一段\n适龄调整后的第二段' },
    latest_content_version: 1,
  }
  const patches = []
  const previews = []
  const adoptions = []
  const adoptedGroup = {
    ...splitDetail.raw_candidate.group_activity,
    process: '拆分原过程第一段\n适龄调整后的第二段',
  }
  const blankGroup = {
    theme: '',
    objectives: '',
    preparation: '',
    key_points: '',
    difficult_points: '',
    process: '',
  }
  const originalBlankPlan = planFixture(1, {
    ...EDITOR_CONTENT,
    group_activity: blankGroup,
  })
  let serverPlan = originalBlankPlan
  const fetchImpl = router({
    'GET /api/daily-plans/p1/ai-candidates/split-cand': () => jsonResponse(200, splitDetail),
    'GET /api/daily-plans/p1/ai-candidates/adapt-cand': () => jsonResponse(200, adaptDetail),
    'POST /api/daily-plans/p1/ai-candidates/split-cand/preview-adoption': ({ body }) => {
      previews.push(body)
      return jsonResponse(200, {
        preview_token: 'preview-token',
        expires_at: 'x',
        content_version: serverPlan.current_content_version,
        candidate_id: 'split-cand',
        selected_targets: ['group_activity'],
        before: { group_activity: EDITOR_CONTENT.group_activity },
        after: { group_activity: adoptedGroup },
        warnings: [],
      })
    },
    'POST /api/daily-plans/p1/ai-candidates/split-cand/adopt': ({ body }) => {
      adoptions.push(body)
      serverPlan = planFixture(2, {
        ...EDITOR_CONTENT,
        group_activity: adoptedGroup,
      })
      serverPlan.content.split_baseline = {
        group_activity_process: splitDetail.raw_candidate.group_activity.process,
      }
      return jsonResponse(200, {
        changed: true,
        plan_id: 'p1',
        content_id: 'cc2',
        content_version: 2,
        candidate_id: 'split-cand',
        selected_targets: ['group_activity'],
        request_id: body.request_id,
      })
    },
    'GET /api/daily-plans/p1': () => jsonResponse(200, serverPlan),
    'PATCH /api/daily-plans/p1': ({ body }) => {
      patches.push(body)
      return jsonResponse(200, planFixture(2, body.adopted_content))
    },
  })
  const editor = await setupEditor(fetchImpl)
  const { state } = editor
  state.applyPlan(originalBlankPlan)
  await settle()
  state.onAiActionStart('daily_lesson_split')
  await state.onSplitGenerated({
    id: 'split-task',
    plan_id: 'p1',
    task_type: 'daily_lesson_split',
    status: 'succeeded',
    candidate_id: 'split-cand',
    input_summary: { content_version: 1, target_grade: 'middle' },
  })
  await settle()
  assert.equal(state.form.value.group_activity.theme, '自动填入主题')
  assert.equal(state.layoutSection.value, 'group')
  assert.equal(state.splitFlow.value.autoFilled, true)
  assert.equal(state.splitFlow.value.originalProcess, '拆分原过程第一段\n拆分原过程第二段')
  // A fresh split still shows the one live process unchanged: no adapted
  // comparison and no invented red before the child task result arrives.
  assert.equal(
    state.splitProcessSegments.value.map((segment) => segment.text).join(''),
    '拆分原过程第一段\n拆分原过程第二段',
  )
  assert.equal(state.splitProcessHasChanges.value, false)

  // A teacher edit made while the adapt task is still running must win: the
  // normal-success auto-adopt is skipped and the manual accept stays stale.
  state.form.value.group_activity.process = '教师回复后新过程'
  await settle()
  await state.onAdaptUpdated({
    id: 'adapt-task',
    plan_id: 'p1',
    task_type: 'daily_process_adapt',
    status: 'succeeded',
    candidate_id: 'adapt-cand',
    input_summary: {
      content_version: 1,
      source_split_candidate_id: 'split-cand',
      source_split_content_version: 1,
    },
    execution: { id: 'e-adapt' },
  })
  await settle()
  assert.equal(state.splitFlow.value.status, 'ready')
  // The teacher's mid-generation edit stays the one rendered process; it is
  // red against the frozen original split process, and the unapplied adapted
  // text is never previewed as the current process.
  const midEditSegments = state.splitProcessSegments.value
  assert.equal(midEditSegments.map((segment) => segment.text).join(''), '教师回复后新过程')
  assert.equal(state.splitProcessHasChanges.value, true)
  assert.ok(midEditSegments.some((segment) => segment.changed))
  assert.equal(previews.length, 0, 'a mid-generation edit skips auto adoption')

  assert.equal(state.splitReviewStale.value, true)
  await state.adoptSplitAdaptInline()
  state.cancelSplitAdaptInline()
  assert.equal(
    state.form.value.group_activity.process,
    '教师回复后新过程',
    'stale accept/cancel never discards a newer process edit',
  )
  assert.equal(previews.length, 0, 'stale review never requests adoption')

  // An unrelated group edit blocks whole-group adoption (tested below in the
  // cancel flow); here the process is restored so the clean review can adopt.
  state.form.value.group_activity.process = '拆分原过程第一段\n拆分原过程第二段'
  await settle()

  // The untouched original version may legitimately have a blank group: the
  // auto-fill is local-only and must still be adoptable.
  assert.equal(state.plan.value.content.adopted_content.group_activity.process, '')
  assert.equal(state.splitReviewStale.value, false)

  // A newer saved version with the same source group (ordinary autosave) is
  // still safe; a genuine saved target change is stale.
  state.plan.value = planFixture(2, {
    ...EDITOR_CONTENT,
    group_activity: {
      ...splitDetail.raw_candidate.group_activity,
    },
  })
  await settle()
  assert.equal(
    state.splitReviewStale.value,
    false,
    'unrelated saved field with the untouched split group stays adoptable',
  )
  state.plan.value = planFixture(2, {
    ...EDITOR_CONTENT,
    group_activity: {
      ...splitDetail.raw_candidate.group_activity,
      process: '教师手工保存的新过程',
    },
  })
  await settle()
  assert.equal(
    state.splitReviewStale.value,
    true,
    'a genuinely newer saved target change is read-only',
  )
  state.plan.value = originalBlankPlan
  await settle()

  // Clean v1 review: the server-owned split adoption writes the real baseline
  // and candidate provenance; it is not a fake manual-save provenance.  A
  // normal save clicked immediately after accepting must wait for adoption and
  // must never write the old process back over the accepted text.
  assert.equal(state.splitReviewStale.value, false)
  const adoption = state.adoptSplitAdaptInline()
  const concurrentSave = state.saveCurrent()
  const [saveResult] = await Promise.all([concurrentSave, adoption])
  await settle()
  assert.equal(saveResult, 'unchanged')
  assert.equal(previews.length, 1)
  assert.equal(adoptions.length, 1)
  assert.equal(
    fetchImpl.calls.some(
      (call) => call.method === 'POST' && call.path === '/api/local/ai/tasks',
    ),
    false,
    'accepting the comparison never starts a duplicate AI task',
  )
  assert.deepEqual(previews[0].selected_targets, ['group_activity'])
  assert.equal(
    previews[0].edited_candidate.group_activity.process,
    '拆分原过程第一段\n适龄调整后的第二段',
  )
  assert.equal(
    previews[0].edited_candidate.group_activity.theme,
    '自动填入主题',
  )
  assert.equal(state.splitFlow.value.applied, true)
  assert.equal(state.splitFlow.value.appliedVersion, 2)
  assert.equal(state.plan.value.current_content_version, 2)
  assert.equal(
    state.form.value.group_activity.process,
    '拆分原过程第一段\n适龄调整后的第二段',
  )
  assert.equal(await state.saveCurrent(), 'unchanged')
  assert.equal(patches.length, 0, 'adoption already saved; no duplicate manual write')

  const reopened = await setupEditor(router({}))
  reopened.state.applyPlan(serverPlan)
  await settle()
  assert.equal(
    reopened.state.form.value.group_activity.process,
    '拆分原过程第一段\n适龄调整后的第二段',
    'the adopted process is present after reopening',
  )
  assert.equal(
    reopened.state.splitProcessBaseline.value,
    '拆分原过程第一段\n拆分原过程第二段',
    'the real split baseline survives reopen instead of staying null',
  )
  // The reopened process is compared with that frozen baseline: the adapted
  // line is red and the reconstructed text is exactly the saved process.
  const reopenedSegments = reopened.state.splitProcessSegments.value
  assert.equal(
    reopenedSegments.map((segment) => segment.text).join(''),
    '拆分原过程第一段\n适龄调整后的第二段',
  )
  assert.equal(reopened.state.splitProcessHasChanges.value, true)
  assert.ok(reopenedSegments.some((segment) => segment.changed))

  // A genuine edit started before the async split result must not be replaced.
  const lateEdit = await setupEditor(router({
    'GET /api/daily-plans/p1/ai-candidates/split-cand': () => jsonResponse(200, splitDetail),
  }))
  lateEdit.state.applyPlan(planFixture(1, EDITOR_CONTENT))
  await settle()
  lateEdit.state.onAiActionStart('daily_lesson_split')
  lateEdit.state.form.value.group_activity.theme = '教师 waited 编辑'
  lateEdit.state.touchEpoch()
  await lateEdit.state.onSplitGenerated({
    id: 'split-task',
    plan_id: 'p1',
    task_type: 'daily_lesson_split',
    status: 'succeeded',
    candidate_id: 'split-cand',
    input_summary: { content_version: 1, target_grade: 'middle' },
  })
  await settle()
  assert.equal(
    lateEdit.state.form.value.group_activity.theme,
    '教师 waited 编辑',
    'a genuine edit made before the async split response stays live',
  )

  // Explicit cancel on a clean review restores the original split process.
  const cancelState = await setupEditor(router({
    'GET /api/daily-plans/p1/ai-candidates/split-cand': () => jsonResponse(200, splitDetail),
    'GET /api/daily-plans/p1/ai-candidates/adapt-cand': () => jsonResponse(200, adaptDetail),
  }))
  cancelState.state.applyPlan(planFixture(1, EDITOR_CONTENT))
  await settle()
  cancelState.state.onAiActionStart('daily_lesson_split')
  await cancelState.state.onSplitGenerated({
    id: 'split-task',
    plan_id: 'p1',
    task_type: 'daily_lesson_split',
    status: 'succeeded',
    candidate_id: 'split-cand',
    input_summary: { content_version: 1, target_grade: 'middle' },
  })
  await cancelState.state.onAdaptUpdated({
    id: 'adapt-task',
    plan_id: 'p1',
    task_type: 'daily_process_adapt',
    status: 'succeeded',
    candidate_id: 'adapt-cand',
    input_summary: {
      content_version: 1,
      source_split_candidate_id: 'split-cand',
      source_split_content_version: 1,
    },
    execution: { id: 'e-adapt' },
  })
  await settle()
  // Cancel may restore only the process; a newer unrelated theme edit stays.
  cancelState.state.form.value.group_activity.theme = '取消时保留的新主题'
  await settle()
  assert.equal(cancelState.state.splitCancelStale.value, false)
  cancelState.state.cancelSplitAdaptInline()
  assert.equal(
    cancelState.state.form.value.group_activity.process,
    '拆分原过程第一段\n拆分原过程第二段',
  )
  assert.equal(
    cancelState.state.form.value.group_activity.theme,
    '取消时保留的新主题',
    'cancel never discards an unrelated newer edit',
  )
  assert.equal(cancelState.state.splitFlow.value.cancelled, true)
  editor.unmount()
  reopened.unmount()
  lateEdit.unmount()
  cancelState.unmount()
  ok('split: auto-fills group and focuses immediately; stale edits protected; accept/modify/cancel; save/reopen')
}


const ANON_DETAIL = {
  ...DETAIL,
  id: 'act-anon',
  version_no: 1,
  title: '匿名活动',
  author_teacher_id: null,
  author_name: '已重置的教师',
  section_codes: ['morning_games', 'group_activity'],
  sections: [
    {
      section_code: 'morning_games',
      section_title: '晨间活动',
      content_schema_version: 1,
      content: [
        { group_kind: 'collective', games: [{ name: '匿名游戏' }], focus_guidance: '', shared_objectives: '', guidance_points: '' },
      ],
    },
    {
      section_code: 'group_activity',
      section_title: '集体活动',
      content_schema_version: 1,
      content: { ...GROUP, theme: '匿名集体活动' },
    },
  ],
}
const OTHER_DETAIL = {
  ...DETAIL,
  id: 'act-other',
  version_no: 1,
  title: '他人活动',
  author_teacher_id: 't2',
  author_name: '李老师',
}
function browserSummary(detail) {
  return {
    id: detail.id, version_no: detail.version_no, title: detail.title, age_band: detail.age_band,
    summary: detail.summary, tags: detail.tags, author_teacher_id: detail.author_teacher_id,
    author_name: detail.author_name, section_codes: detail.section_codes,
    updated_at: detail.updated_at, snippet: detail.snippet,
  }
}
function deferred() {
  let resolve
  let reject
  const promise = new Promise((yes, no) => { resolve = yes; reject = no })
  return { promise, resolve, reject }
}

async function testBrowserAnonymousMixedOwnershipAndCarryIn() {
  const routes = browserRoutes({
    'GET /api/local/collaboration/library/activities': () =>
      jsonResponse(200, { items: [browserSummary(DETAIL), browserSummary(ANON_DETAIL), browserSummary(OTHER_DETAIL)], total: 3 }),
    'GET /api/local/collaboration/library/activities/act-anon': () =>
      jsonResponse(200, { ...ANON_DETAIL, version_no: 1 }),
    'GET /api/local/collaboration/library/activities/act-other': () =>
      jsonResponse(200, { ...OTHER_DETAIL, version_no: 1 }),
    'POST /api/local/collaboration/library/activities/act-anon/withdraw': () =>
      jsonResponse(403, { error: { code: 'LIBRARY_FORBIDDEN', message: '非本人活动不能撤回' } }),
  })
  const { state, emitted } = setupBrowser({ routes, initialSection: 'morning_games' })
  await waitUntil(() => state.results.value.length === 3, 'mixed library list')
  assert.equal(state.results.value[0].author_teacher_id, 't1')
  assert.equal(Object.hasOwn(state.results.value[1], 'author_teacher_id'), true)
  assert.equal(state.results.value[1].author_teacher_id, null)
  assert.equal(state.results.value[1].author_name, '已重置的教师')
  assert.equal(state.results.value[2].author_teacher_id, 't2')
  const existingBefore = state.currentPlain('group_activity')
  assert.match(existingBefore, /科学：会吸的铁/)

  await state.openDetail(state.results.value[1])
  await settle()
  assert.equal(state.detail.value.id, 'act-anon')
  assert.equal(Object.hasOwn(state.detail.value, 'author_teacher_id'), true)
  assert.equal(state.detail.value.author_teacher_id, null)
  assert.equal(state.isOwnActivity.value, false, 'anonymous activity grants no self-management')
  state.withdrawConfirm.value = true
  await state.withdraw()
  await settle()
  assert.equal(state.actionError.value, '非本人活动不能撤回')
  assert.equal(state.detail.value.id, 'act-anon')
  assert.equal(state.detail.value.author_teacher_id, null)
  assert.equal(state.currentHas('group_activity'), true)
  assert.deepEqual([...state.selectedSections.value], ['morning_games'])
  assert.equal(state.canApply.value, true)
  state.applyToDraft()
  const applied = emitted.find((event) => event[0] === 'apply')
  assert.ok(applied)
  assert.equal(applied[1].activity_id, 'act-anon')
  assert.deepEqual(applied[1].sections.map((item) => item.section_code), ['morning_games'])
  assert.equal(Object.keys(applied[1].replace).length, 0)
  assert.equal(state.currentPlain('group_activity'), existingBefore, 'existing local text stays untouched')

  state.toggleSelected('morning_games', false)
  state.toggleSelected('group_activity', true)
  await settle()
  assert.equal(state.canApply.value, false, 'existing content requires an explicit replace')
  assert.match(state.blockedReason.value, /默认保留/)
  state.setReplace('group_activity', true)
  await settle()
  assert.equal(state.canApply.value, true)

  await state.openDetail(state.results.value[0])
  await settle()
  assert.equal(state.isOwnActivity.value, true)
  state.requestUpdate()
  assert.equal(emitted.filter((event) => event[0] === 'request-update').length, 1)
  await state.openDetail(state.results.value[2])
  await settle()
  assert.equal(state.isOwnActivity.value, false, 'another teacher activity is not self-managed')
  ok('browser: normal and anonymous mixed list/detail; anonymous has no self-management and carry-in preserves existing text')
}

async function testBrowserAnonymousCarryInThroughRealEditor() {
  const patches = []
  let patchVersion = 1
  const fetchImpl = router({
    'PATCH /api/daily-plans/p1': ({ body }) => {
      patches.push(body)
      patchVersion += 1
      const next = planFixture(patchVersion, body.adopted_content)
      next.content.raw_lesson_plan = body.raw_lesson_plan
      return jsonResponse(200, next)
    },
  })
  const editor = await setupEditor(fetchImpl)
  const { state } = editor
  state.applyPlan(planFixture(1, SAVED))
  await settle()
  const existingTheme = state.form.value.group_activity.theme
  const existingTalk = state.form.value.morning_talk.topic
  state.applyLibraryToDraft({
    activity_id: 'act-anon',
    version_no: 1,
    title: '匿名活动',
    sections: [
      { section_code: 'morning_games', content: ANON_DETAIL.sections[0].content },
    ],
    replace: {},
    warnings: [],
  })
  await settle()
  assert.equal(state.form.value.morning_games.length, 1)
  assert.equal(state.form.value.morning_games[0].games[0].name, '匿名游戏')
  assert.equal(state.form.value.group_activity.theme, existingTheme)
  assert.equal(state.form.value.morning_talk.topic, existingTalk)
  assert.equal(await state.saveCurrent(), 'saved')
  assert.equal(patches.length, 1)
  assert.deepEqual(patches[0].activity_sources, {
    morning_games: { activity_id: 'act-anon', version_no: 1 },
  })
  assert.equal(JSON.stringify(patches[0]).includes('author_teacher_id'), false)
  assert.equal(patches[0].adopted_content.group_activity.theme, existingTheme)
  editor.unmount()
  ok('editor: anonymous library activity carry-in keeps existing text and carries only the imported section source')
}

async function testBrowserMissingTeacherIdHasNoSelfManagement() {
  const routes = browserRoutes({
    'GET /api/local/collaboration/status': () =>
      jsonResponse(200, { configured: true, connected: true, teacher: null, message: null }),
  })
  const { state } = setupBrowser({ routes })
  await waitUntil(() => state.results.value.length === 1, 'search without teacher id')
  await state.openDetail(state.results.value[0])
  await settle()
  assert.equal(state.teacherId.value, null)
  assert.equal(state.detail.value.author_teacher_id, 't1')
  assert.equal(state.isOwnActivity.value, false, 'empty current teacher id never grants self-management')
  ok('browser: no current teacher id means no self-management even for an authored detail')
}

async function testBrowserLateResponsesAcrossReopen() {
  const firstSearch = deferred()
  const firstDetail = deferred()
  let searchCalls = 0
  let detailCalls = 0
  const routes = browserRoutes({
    'GET /api/local/collaboration/library/activities': () => {
      searchCalls += 1
      if (searchCalls === 1) return firstSearch.promise
      return jsonResponse(200, { items: [browserSummary(DETAIL)], total: 1 })
    },
    'GET /api/local/collaboration/library/activities/act-1': () => {
      detailCalls += 1
      if (detailCalls === 1) return firstDetail.promise
      return jsonResponse(200, { ...DETAIL, version_no: 2 })
    },
  })
  const browser = setupBrowser({ routes })
  await waitUntil(() => searchCalls === 1, 'first search request')
  browser.props.open = false
  await vue.nextTick()
  await settle()
  browser.props.open = true
  await vue.nextTick()
  await waitUntil(() => browser.state.results.value.length === 1, 'reopened search')
  assert.equal(browser.state.results.value[0].id, 'act-1')
  firstSearch.resolve(jsonResponse(200, { items: [{ ...browserSummary(ANON_DETAIL), id: 'act-old' }], total: 1 }))
  await settle()
  assert.equal(browser.state.results.value.length, 1)
  assert.equal(browser.state.results.value[0].id, 'act-1', 'late old search ignored after reopen')
  const pendingDetail = browser.state.openDetail(browser.state.results.value[0])
  await waitUntil(() => detailCalls === 1, 'first detail request')
  browser.props.open = false
  await vue.nextTick()
  await settle()
  browser.props.open = true
  await vue.nextTick()
  await waitUntil(() => browser.state.results.value.length === 1, 'reopened search after detail')
  firstDetail.resolve(jsonResponse(200, { ...ANON_DETAIL, version_no: 2 }))
  await pendingDetail
  await settle()
  assert.equal(browser.state.detail.value, null, 'late old detail ignored after close/reopen')
  assert.equal(browser.state.detailError.value, '')
  ok('browser: late search/detail responses are ignored after dialog close and reopen')
}


await testShareCreate()
await testShareDirtyAndUpdate()
await testBrowserSearchDetailApply()
await testBrowserStaleFailureUpdateWithdraw()
await testBrowserLoadMoreAndRace()
await testDisconnectedAndEditorEntryPoints()
await testGradeDefaultsForNewDrafts()
await testEditorApplyAndSourcePayload()
await testConflictKeepsPendingSources()
await testSparseUntouchedSectionsSurviveLibrarySave()
await testPredatedEditsAndClearsSurviveLibrarySave()
await testShareTitlePrivacy()
await testSplitAutofillAndAdaptComparison()
await testSplitModifyRevision()
await testBrowserAnonymousMixedOwnershipAndCarryIn()
await testBrowserAnonymousCarryInThroughRealEditor()
await testBrowserMissingTeacherIdHasNoSelfManagement()
await testBrowserLateResponsesAcrossReopen()
console.log(`school-activity-library-ui: ${passed} checks passed`)
