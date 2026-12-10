/**
 * 2026-12-09 daily process_change regression.
 *
 * Read DTO: raw_candidate.process_change + group_activity.process (legacy
 * candidates keep raw_candidate.process). Adoption DTO: preview-adoption and
 * adopt always send {"process": "..."} for daily_process_adapt, even when the
 * candidate body uses the new shape.
 *
 * Counterexample: a manual adapt candidate inserts the first step; the teacher
 * changes 「摸纸筒」 to 「教师补充：轻摸纸筒」. The preview body must be
 * {"process": <full edited text>} and never {"group_activity": ...}.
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
const candidateFile = path.join(d1Dir, 'views', 'CandidatePreview.vue')
const editorFile = path.join(d1Dir, 'views', 'EditorView.vue')
const candidateSource = fs.readFileSync(candidateFile, 'utf8')
const editorSource = fs.readFileSync(editorFile, 'utf8')

let passed = 0
function ok(name) {
  passed += 1
  console.log(`  ok - ${name}`)
}
for (const [filename, source, id] of [
  [candidateFile, candidateSource, 'CandidatePreview'],
  [editorFile, editorSource, 'EditorView'],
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

const moduleCache = new Map()
function loadTs(file) {
  const resolved = path.isAbsolute(file) ? file : path.join(d1Dir, file)
  if (moduleCache.has(resolved)) return moduleCache.get(resolved)
  const js = ts.transpileModule(fs.readFileSync(resolved, 'utf8'), {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      esModuleInterop: true,
    },
  }).outputText
  const module = { exports: {} }
  moduleCache.set(resolved, module.exports)
  const localRequire = (spec) => {
    const base = path.resolve(path.dirname(resolved), spec)
    for (const candidate of [base, `${base}.ts`, path.join(base, 'index.ts')]) {
      if (fs.existsSync(candidate)) return loadTs(candidate)
    }
    throw new Error(`cannot resolve ${spec} from ${resolved}`)
  }
  vm.runInNewContext(
    js,
    {
      module, exports: module.exports, require: localRequire,
      console, JSON, Math, Number, String, Object, Array,
    },
    { filename: resolved },
  )
  return module.exports
}
const pc = loadTs('process-compare.ts')
const dpc = loadTs('daily-process-change.ts')
const ai = loadTs('ai.ts')

const BEFORE = ['一、导入', '师：摸纸筒。', '二、探索', '师：观察。', '三、结束'].join('\n')
const INSERTED = [
  '一、排队', '师：摸纸筒。', '二、导入', '师：拿出纸筒。',
  '三、探索', '师：观察。', '四、结束',
].join('\n')
const EDITED = INSERTED.replace('师：摸纸筒。', '师：教师补充：轻摸纸筒。')

function joined(segments) {
  return segments.map((segment) => segment.text).join('')
}
function changed(segments) {
  return segments.filter((segment) => segment.changed).map((segment) => segment.text).join('')
}
function testPureMetadata() {
  assert.deepEqual(JSON.parse(JSON.stringify(pc.parseProcessChange({
    operation: 'no_change',
  }))), { operation: 'no_change', stepIndex: null, afterStepIndex: null })
  assert.deepEqual(JSON.parse(JSON.stringify(pc.parseProcessChange({
    operation: 'replace', step_index: 2,
  }))), { operation: 'replace', stepIndex: 2, afterStepIndex: null })
  assert.deepEqual(JSON.parse(JSON.stringify(pc.parseProcessChange({
    operation: 'insert', after_step_index: 0,
  }))), { operation: 'insert', stepIndex: null, afterStepIndex: 0 })
  assert.equal(pc.parseProcessChange({ operation: 'replace', step_index: 0 }), null)
  assert.equal(pc.parseProcessChange({ operation: 'insert', after_step_index: -1 }), null)
  assert.equal(pc.parseProcessChange({ operation: 'other' }), null)
  assert.equal(pc.parseProcessChange(null), null)
  ok('metadata: no_change/replace/insert use the agreed 1-based fields')
}
function testPureRedlines() {
  const duplicateBefore = ['一、导入', '师：一样。', '二、导入', '师：一样。', '三、结束'].join('\n')
  const replacedSecond = duplicateBefore.replace(
    '二、导入\n师：一样。', '二、导入\n师：换一换。',
  )
  const replace = pc.processChangeRedline(duplicateBefore, replacedSecond, {
    operation: 'replace', stepIndex: 2, afterStepIndex: null,
  })
  assert.equal(joined(replace), replacedSecond)
  assert.equal(changed(replace), '二、导入\n师：换一换。', 'index 2 is red, identical index 1 stays normal')

  const insert = pc.processChangeRedline(BEFORE, INSERTED, {
    operation: 'insert', stepIndex: null, afterStepIndex: 0,
  })
  assert.equal(joined(insert), INSERTED)
  assert.equal(changed(insert), '一、排队\n师：摸纸筒。', 'only the inserted first unit is red')
  assert.ok(!changed(insert).includes('二、导入'), 'renumbered existing units stay normal')
  assert.ok(!changed(insert).includes('四、结束'), 'shifted numbering stays normal')

  const same = pc.processChangeRedline(BEFORE, BEFORE, {
    operation: 'no_change', stepIndex: null, afterStepIndex: null,
  })
  assert.equal(joined(same), BEFORE, 'no_change keeps the whole process')
  assert.equal(changed(same), '', 'no_change marks nothing red')
  ok('redline: replace/insert red exactly one first-level unit; no_change keeps all normal')
}
function testReadAndAdoptionDtos() {
  const rawChange = { operation: 'insert', after_step_index: 0 }
  assert.deepEqual(JSON.parse(JSON.stringify(dpc.candidateProcessChange({
    raw_candidate: { process_change: rawChange },
  }))), { operation: 'insert', stepIndex: null, afterStepIndex: 0 })
  assert.deepEqual(JSON.parse(JSON.stringify(dpc.candidateProcessChange({
    raw_candidate: {},
    process_change: { operation: 'replace', step_index: 3 },
  }))), { operation: 'replace', stepIndex: 3, afterStepIndex: null }, 'detail-level metadata is also read')
  assert.equal(dpc.candidateProcessChange({ raw_candidate: {} }), null)

  assert.equal(ai.adaptEditFromRaw({ group_activity: { process: INSERTED } }), INSERTED, 'new read DTO')
  assert.equal(ai.adaptEditFromRaw({ process: BEFORE }), BEFORE, 'legacy read DTO')
  assert.deepEqual(
    JSON.parse(JSON.stringify(ai.buildAdaptCandidate(EDITED))),
    { process: EDITED },
    'adoption DTO always keeps the historical process field',
  )
  assert.equal('group_activity' in ai.buildAdaptCandidate(EDITED), false, 'adoption DTO never sends the read shape')
  assert.equal(dpc.previewProcessText({ process: '甲' }), '甲')
  assert.equal(dpc.previewProcessText({ 'group_activity.process': '乙' }), '乙')
  assert.equal(dpc.previewProcessText({ group_activity: { process: '丙' } }), '丙')
  ok('DTOs: read uses process_change/group_activity.process; adoption always uses {process}')
}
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
      module, exports: module.exports,
      require: (spec) => this._require(spec, harness._currentFile),
      console, Date, JSON, Math, Promise, setTimeout, clearTimeout,
      setInterval, clearInterval, btoa, atob, TextEncoder,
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
    if (spec.endsWith('.vue')) return {}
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

  unmount() { for (const hook of this.unmounts) hook() }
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

function newAdaptCandidate(overrides = {}) {
  return {
    id: 'cand-adapt',
    plan_id: 'p1',
    task_id: 'task-adapt',
    execution_id: 'exec-adapt',
    task_type: 'daily_process_adapt',
    contract_version: 1,
    schema_version: 1,
    adoption_state: 'eligible',
    available_targets: ['group_activity.process'],
    latest_content_version: 3,
    created_at: '2026-12-09T10:00:00Z',
    raw_candidate: {
      process_change: { operation: 'insert', after_step_index: 0 },
      group_activity: { process: INSERTED },
    },
    source: {
      content_version: 3,
      target_grade: 'middle',
      dependency_hash: 'dep',
      dependencies: {},
      source_excerpt: { process: BEFORE },
    },
    ...overrides,
  }
}
function newStageV3AdaptCandidate(overrides = {}) {
  return newAdaptCandidate({
    contract_version: 2,
    source: {
      content_version: 3,
      target_grade: 'middle',
      dependency_hash: 'dep',
      dependencies: {
        adapt_protocol: 'stage_v3',
        adapt_source_revision: 5,
      },
      source_excerpt: {
        process: BEFORE,
        split_baseline: { group_activity_process: BEFORE },
      },
    },
    ...overrides,
  })
}
function previewResponse(candidate, body) {
  const edited = body.edited_candidate ?? {}
  const text = typeof edited.process === 'string' ? edited.process : ''
  const key = (body.selected_targets ?? []).includes('process')
    ? 'process'
    : 'group_activity.process'
  return {
    preview_token: 'tok-adapt',
    expires_at: '2026-12-09T12:00:00Z',
    content_version: 3,
    candidate_id: candidate.id,
    selected_targets: body.selected_targets,
    before: { [key]: BEFORE },
    after: { [key]: text },
    warnings: [],
  }
}

function adoptResponse(candidate, body) {
  return {
    changed: true,
    plan_id: 'p1',
    content_id: 'content-4',
    content_version: 4,
    candidate_id: candidate.id,
    selected_targets: ['group_activity.process'],
    request_id: body.request_id,
  }
}

async function waitReady(state) {
  for (let i = 0; i < 10 && state.phase.value !== 'ready'; i += 1) {
    await new Promise((resolve) => setTimeout(resolve, 0))
  }
}

async function mountCandidate(candidate, extra = {}) {
  const api = scriptedClient({
    getHandler: async () => candidate,
    postHandler: extra.postHandler ?? (async (url, body) => {
      if (url.endsWith('/preview-adoption')) return previewResponse(candidate, body)
      if (url.endsWith('/adopt')) return adoptResponse(candidate, body)
      throw new Error(`unexpected POST ${url}`)
    }),
  })
  const harness = new Harness({ '../client': api.client, '../operations': api.operations })
  const built = harness.setup('views/CandidatePreview.vue', {
    open: true,
    planId: 'p1',
    candidateId: candidate.id,
    contentVersion: 3,
    saveBody: extra.saveBody ?? (async () => 'unchanged'),
    hasUnsavedChanges: extra.hasUnsavedChanges,
    captureEpoch: () => 7,
    ...(extra.props ?? {}),
  })
  await waitReady(built.state)
  return { harness, api, ...built }
}
async function testCounterexampleAdoptionDto() {
  const candidate = newAdaptCandidate()
  const mounted = await mountCandidate(candidate)
  const { state, api, emitted } = mounted
  assert.equal(state.phase.value, 'ready')

  const change = JSON.parse(JSON.stringify(state.processChange.value))
  assert.deepEqual(change, { operation: 'insert', stepIndex: null, afterStepIndex: 0 })
  assert.deepEqual(JSON.parse(JSON.stringify(state.explicitProcessTarget.value)), { mode: 'insert', index: 0 })
  assert.equal(state.adaptProcessRows.value.length, 0, 'new metadata shows one current copy, not aligned rows')
  assert.equal(joined(state.explicitProcessDiff.value), INSERTED)
  assert.equal(changed(state.explicitProcessDiff.value), '一、排队\n师：摸纸筒。')
  assert.match(state.adaptProcessLabel.value, /新增/)
  assert.match(state.adaptProcessLabel.value, /编号顺延不标红/)
  state.adaptForm.value = EDITED
  await state.requestPreview()
  const previewCall = api.calls.find(
    (call) => call.method === 'POST' && call.url.endsWith('/preview-adoption'),
  )
  assert.ok(previewCall, 'the adoption preview is requested')
  assert.deepEqual(
    JSON.parse(JSON.stringify(previewCall.body.edited_candidate)),
    { process: EDITED },
    'adoption DTO uses the historical {process} shape even for a new-shape candidate',
  )
  assert.equal('group_activity' in previewCall.body.edited_candidate, false)
  assert.deepEqual(
    JSON.parse(JSON.stringify(previewCall.body.selected_targets)),
    ['group_activity.process'],
  )

  await state.adopt()
  const adoptCall = api.calls.find(
    (call) => call.method === 'POST' && call.url.endsWith('/adopt'),
  )
  assert.ok(adoptCall, 'adopt uses the previewed token')
  assert.equal(adoptCall.body.preview_token, 'tok-adapt')
  const adopted = emitted.filter((event) => event[0] === 'adopted')
  assert.equal(adopted.length, 1)
  assert.deepEqual(
    JSON.parse(JSON.stringify(adopted[0][5])),
    { meta: { operation: 'insert', stepIndex: null, afterStepIndex: 0 }, baseline: BEFORE },
    'the redline context is the frozen input process and exact operation/index',
  )

  await state.load()
  assert.equal(state.adaptForm.value, INSERTED, 'reopening reads group_activity.process from the immutable candidate')
  mounted.harness.unmount()
  ok('counterexample: insert first step, teacher edits it, preview sends {process}, adopt and reopen stay correct')
}
async function testNoChangeAndCancel() {
  const candidate = newAdaptCandidate({
    id: 'cand-nochange',
    raw_candidate: {
      process_change: { operation: 'no_change' },
      group_activity: { process: BEFORE },
    },
  })
  const mounted = await mountCandidate(candidate)
  const { state, api } = mounted
  assert.equal(state.processChange.value.operation, 'no_change')
  assert.equal(state.explicitProcessTarget.value, null)
  assert.equal(state.adaptProcessRows.value.length, 0)
  assert.equal(joined(state.explicitProcessDiff.value), BEFORE, 'no_change keeps the whole process')
  assert.equal(changed(state.explicitProcessDiff.value), '', 'no_change marks nothing red')
  assert.match(state.adaptProcessLabel.value, /无需调整/)

  state.adaptForm.value = '教师临时改动'
  state.cancelEdit()
  assert.equal(state.adaptForm.value, BEFORE, 'cancel restores the candidate process')
  assert.equal(
    api.calls.filter((call) => call.method === 'POST').length,
    0,
    'cancel performs zero writes',
  )
  mounted.harness.unmount()
  ok('no_change: whole process remains visible and unreddened; cancel restores without writing')
}
async function testEditingDuringPreviewWait() {
  let release
  const gate = new Promise((resolve) => { release = resolve })
  let dirty = false
  const mounted = await mountCandidate(newAdaptCandidate(), {
    saveBody: async () => { await gate; return 'unchanged' },
    hasUnsavedChanges: () => dirty,
  })
  const pending = mounted.state.requestPreview()
  await new Promise((resolve) => setTimeout(resolve, 0))
  mounted.state.adaptForm.value = '等待期间教师编辑'
  dirty = true
  release()
  await pending
  assert.match(mounted.state.errorText.value, /未保存输入/)
  assert.equal(
    mounted.api.calls.filter(
      (call) => call.method === 'POST' && call.url.endsWith('/preview-adoption'),
    ).length,
    0,
    'a new unsaved edit during the protective save never opens a stale preview',
  )
  assert.equal(mounted.state.adaptForm.value, '等待期间教师编辑', 'the teacher edit is preserved')
  mounted.harness.unmount()
  ok('waiting edit: the live draft stays and no stale adoption preview is sent')
}
async function testLegacyCandidateKeepsOldBehavior() {
  const candidate = newAdaptCandidate({
    id: 'cand-legacy',
    available_targets: ['process'],
    raw_candidate: { process: INSERTED },
  })
  const mounted = await mountCandidate(candidate)
  const { state, api } = mounted
  assert.equal(state.processChange.value, null, 'legacy candidate has no metadata')
  assert.equal(state.explicitProcessTarget.value, null)
  assert.ok(state.adaptProcessRows.value.length > 0, 'legacy free adapt keeps side-by-side rows')
  assert.deepEqual(JSON.parse(JSON.stringify(state.explicitProcessDiff.value)), [])

  state.adaptForm.value = EDITED
  await state.requestPreview()
  const previewCall = api.calls.find(
    (call) => call.method === 'POST' && call.url.endsWith('/preview-adoption'),
  )
  assert.ok(previewCall)
  assert.deepEqual(
    JSON.parse(JSON.stringify(previewCall.body.edited_candidate)),
    { process: EDITED },
    'legacy adoption DTO is unchanged',
  )
  mounted.harness.unmount()
  ok('legacy candidate without metadata keeps old rows and the same adoption DTO')
}
async function testAdaptRequirementHelpers() {
  assert.equal(dpc.candidateAdaptProtocol({
    source: { dependencies: { adapt_protocol: 'stage_v3', adapt_source_revision: 5 } },
  }), 'stage_v3')
  assert.equal(dpc.candidateAdaptProtocol({
    source: { dependencies: { adapt_protocol: 'stage_v2' } },
  }), 'stage_v2')
  assert.equal(dpc.candidateAdaptProtocol({
    source: { dependencies: {} },
  }), '')
  assert.equal(dpc.adaptUsesNewRule({
    source: { dependencies: { adapt_protocol: 'stage_v3' } },
  }), true)
  assert.equal(dpc.adaptUsesNewRule({
    source: { dependencies: { adapt_protocol: 'stage_v2' } },
  }), false)
  assert.equal(dpc.candidateAdaptBaseline({
    source: { source_excerpt: { split_baseline: { group_activity_process: BEFORE } } },
  }), BEFORE)
  assert.equal(dpc.candidateAdaptBaseline({
    source: { source_excerpt: { source_split_candidate_process: BEFORE } },
  }), BEFORE)
  assert.equal(dpc.candidateAdaptBaseline({
    source: { source_excerpt: { process: BEFORE } },
  }), '', 'model input alone is not a split baseline')
  assert.equal(dpc.candidateAdaptInputProcess({
    source: { source_excerpt: { process: BEFORE } },
  }), BEFORE)
  assert.equal(dpc.candidateAdaptBaseline(null), '')
  assert.equal(dpc.sameAdaptProcess(BEFORE, BEFORE.replace(/\n/g, '\r\n')), true)
  assert.equal(dpc.adaptRequirementUnmet(BEFORE, BEFORE), true)
  assert.equal(dpc.adaptRequirementUnmet(INSERTED, BEFORE), false)
  assert.match(ai.TASK_TYPE_HINTS.daily_lesson_split, /拆分完成后自动/)
  assert.match(ai.TASK_TYPE_HINTS.daily_lesson_split, /人工审核/)
  assert.match(ai.TASK_TYPE_HINTS.daily_process_adapt, /拆分完成后/)
  assert.doesNotMatch(ai.TASK_TYPE_HINTS.daily_process_adapt, /拆分采用后/)
  assert.match(ai.TASK_TYPE_HINTS.daily_process_adapt, /必须新增或实际修改一个一级环节/)
  ok('stage_v3: protocol/baseline/equality helpers; split hint auto-continues into review')
}
async function testV3NoChangeIsIncomplete() {
  const candidate = newStageV3AdaptCandidate({
    id: 'cand-v3-nochange',
    raw_candidate: {
      process_change: { operation: 'no_change' },
      group_activity: { process: BEFORE },
    },
  })
  const mounted = await mountCandidate(candidate)
  const { state, api } = mounted
  assert.equal(state.adaptRequiresTeachingChange.value, true)
  assert.equal(state.adaptBaselineProcess.value, BEFORE)
  assert.equal(state.adaptRequirementUnmetNow.value, true)
  assert.match(state.adaptRequirementMessage.value, /未达标/)
  assert.match(state.adaptRequirementMessage.value, /必须新增或实际修改/)
  assert.match(state.adaptProcessLabel.value, /未达标/)
  assert.doesNotMatch(state.adaptProcessLabel.value, /无需调整/)
  assert.equal(state.splitAdaptRequirementUnmet.value, false)
  await state.adopt()
  assert.match(state.errorText.value, /未达标/)
  assert.equal(
    api.calls.filter(
      (call) => call.method === 'POST' && call.url.endsWith('/adopt'),
    ).length,
    0,
    'an unchanged v3 result is never adopted',
  )
  mounted.harness.unmount()
  ok('v3 no_change: teacher sees 未达标 and adoption is blocked without a request')
}
async function testV3TeacherEditBackToBaselineBlocksAdoption() {
  const changed = BEFORE.replace(
    '二、探索\n师：观察。',
    '二、探索\n师：两人一组摸一摸，说出一个触感差异。',
  )
  const candidate = newStageV3AdaptCandidate({
    id: 'cand-v3-replace',
    raw_candidate: {
      process_change: { operation: 'replace', step_index: 2 },
      group_activity: { process: changed },
    },
  })
  const mounted = await mountCandidate(candidate)
  const { state, api } = mounted
  assert.equal(state.adaptRequirementUnmetNow.value, false)
  state.adaptForm.value = BEFORE
  assert.equal(state.adaptRequirementUnmetNow.value, true)
  await state.adopt()
  assert.match(state.errorText.value, /当前过程仍与拆分基准相同/)
  assert.equal(
    api.calls.filter(
      (call) => call.method === 'POST' && call.url.endsWith('/adopt'),
    ).length,
    0,
  )
  state.adaptForm.value = changed
  assert.equal(state.adaptRequirementUnmetNow.value, false)
  await state.requestPreview()
  await state.adopt()
  assert.equal(
    api.calls.filter(
      (call) => call.method === 'POST' && call.url.endsWith('/adopt'),
    ).length,
    1,
  )
  mounted.harness.unmount()
  ok('v3 teacher edit: reverting to the split baseline is blocked; a real stage change can be adopted')
}
async function testStageV3ServerValidationReasonIsReadable() {
  const changed = BEFORE.replace(
    '二、探索\n师：观察。',
    '二、探索\n\n师：观察。',
  )
  const candidate = newStageV3AdaptCandidate({
    id: 'cand-v3-server',
    raw_candidate: {
      process_change: { operation: 'replace', step_index: 2 },
      group_activity: { process: changed },
    },
  })
  const mounted = await mountCandidate(candidate, {
    postHandler: async (url) => {
      if (url.endsWith('/preview-adoption')) {
        throw new ApiError(
          422,
          '拆分适龄校验未通过：第二环节没有实际教学调整',
          'VALIDATION_ERROR',
        )
      }
      throw new Error('adopt must not be called after a preview 422')
    },
  })
  const { state, api } = mounted
  assert.equal(
    state.adaptRequirementUnmetNow.value,
    false,
    'the client does not guess that an internal layout-only edit is substantive',
  )
  await state.requestPreview()
  assert.match(state.errorText.value, /拆分适龄校验未通过/)
  assert.match(state.errorText.value, /第二环节没有实际教学调整/)
  assert.equal(state.adaptForm.value, changed, 'the current teacher text remains editable')
  assert.equal(state.resultText.value, '', 'a 422 is never presented as adopted')
  assert.equal(
    api.calls.filter((call) => call.method === 'POST' && call.url.endsWith('/adopt')).length,
    0,
  )
  mounted.harness.unmount()
  ok('stage_v3 same text with an internal layout change: real 422 VALIDATION_ERROR reason is shown, no success')
}
async function testStageV2NoChangeKeepsHistoricalBehavior() {
  const candidate = newAdaptCandidate({
    id: 'cand-stage-v2-nochange',
    contract_version: 2,
    raw_candidate: {
      process_change: { operation: 'no_change' },
      group_activity: { process: BEFORE },
    },
    source: {
      content_version: 3,
      target_grade: 'middle',
      dependency_hash: 'dep',
      dependencies: { adapt_protocol: 'stage_v2', adapt_source_revision: 4 },
      source_excerpt: {
        process: BEFORE,
        split_baseline: { group_activity_process: BEFORE },
      },
    },
  })
  const mounted = await mountCandidate(candidate)
  const { state } = mounted
  assert.equal(state.adaptRequiresTeachingChange.value, false)
  assert.equal(state.adaptRequirementUnmetNow.value, false)
  assert.match(state.adaptProcessLabel.value, /无需调整/)
  mounted.harness.unmount()
  ok('stage_v2 no_change: historical readable 无需调整 behavior remains')
}
async function testManualSplitBaselineAndModelInputAreDistinct() {
  const modelInput = [
    '一、导入', '师：看纸筒。', '二、探索', '师：摸一摸。', '三、结束',
  ].join('\n')
  const final = modelInput.replace(
    '二、探索\n师：摸一摸。',
    '二、探索\n师：两人一组摸一摸。',
  )
  const candidate = newStageV3AdaptCandidate({
    id: 'cand-source-distinct',
    raw_candidate: {
      process_change: { operation: 'replace', step_index: 2 },
      group_activity: { process: final },
    },
    source: {
      content_version: 3,
      target_grade: 'middle',
      dependency_hash: 'dep',
      dependencies: { adapt_protocol: 'stage_v3', adapt_source_revision: 5 },
      source_excerpt: {
        process: modelInput,
        split_baseline: { group_activity_process: BEFORE },
      },
    },
  })
  const mounted = await mountCandidate(candidate)
  const { state } = mounted
  assert.equal(state.adaptBaselineProcess.value, BEFORE)
  assert.equal(state.explicitProcessBaseline.value, modelInput)
  assert.equal(state.adaptRequirementUnmetNow.value, false)
  assert.equal(joined(state.explicitProcessDiff.value), final)
  assert.equal(
    changed(state.explicitProcessDiff.value),
    '二、探索\n师：两人一组摸一摸。',
  )
  mounted.harness.unmount()
  ok('manual adapt: split baseline validates completion while redline uses the model input')
}
async function testV3SameTextDifferentLayoutIsUnmet() {
  const candidate = newStageV3AdaptCandidate({
    id: 'cand-v3-layout',
    raw_candidate: {
      process_change: { operation: 'replace', step_index: 2 },
      group_activity: { process: BEFORE.replace(/\n/g, '\r\n') },
    },
  })
  const mounted = await mountCandidate(candidate)
  const { state, api } = mounted
  state.adaptForm.value = `  ${BEFORE.replace(/\n/g, '\r\n')}  `
  assert.equal(state.adaptRequirementUnmetNow.value, true)
  await state.adopt()
  assert.match(state.errorText.value, /当前过程仍与拆分基准相同/)
  assert.equal(
    api.calls.filter(
      (call) => call.method === 'POST' && call.url.endsWith('/adopt'),
    ).length,
    0,
  )
  mounted.harness.unmount()
  ok('v3 same text with different line endings/outer spacing is still incomplete')
}
function testSourceWiring() {
  assert.match(candidateSource, /daily-process-change/, 'CandidatePreview reads the dedicated adapter module')
  assert.match(candidateSource, /buildAdaptCandidate\(adaptForm\.value\)/, 'adoption DTO has no candidate-shape argument')
  assert.doesNotMatch(candidateSource, /buildAdaptCandidate\(adaptForm\.value,/, 'never sends the read shape as edited_candidate')
  assert.doesNotMatch(candidateSource, /adaptCandidateUsesGroupActivity/, 'read-shape detection is not used for adoption')
  assert.match(candidateSource, /data-d1="adapt-process-no-change"/)
  assert.match(candidateSource, /data-d1="split-review-hint"/)
  assert.match(candidateSource, /processChangeRedline\(before, after, splitAdaptChange\.value\)/)

  assert.match(editorSource, /candidateProcessChange\(detail\)/, 'the editor reads change metadata from the candidate')
  assert.match(
    editorSource,
    /const nextProcess = adaptEditFromRaw\(detail\.raw_candidate\)/,
    'the manual 修改指定内容 fill reads group_activity.process',
  )
  assert.match(editorSource, /const noChange = change\?\.operation === 'no_change'/)
  assert.match(editorSource, /processChangeRedline\(baseline, current, splitProcessChange\.value\)/)
  assert.match(editorSource, /flow\.processChange\?\.operation === 'no_change'/)
  assert.match(editorSource, /const activeReviewedProcess = computed/)
  assert.match(editorSource, /processChangeRedline\(before, after, reviewed\.flow\.processChange\)/)
  assert.doesNotMatch(editorSource, /splitReviewProcessSegments/)
  assert.doesNotMatch(editorSource, /split-adapt-result/)
  assert.doesNotMatch(editorSource, /data-d1="split-process-no-change"/)
  const processBlocks = editorSource.match(/data-d1="read-group-process"/g) ?? []
  assert.equal(processBlocks.length, 1, 'the reading page renders exactly one actual process')
  assert.match(editorSource, /flow\.historical \|\| flow\.cancelled \|\| !flow\.processChange/, 'history/old flows keep the legacy display')
  assert.match(editorSource, /processChange: processChange \?\? null/)
  assert.doesNotMatch(editorSource, /splitAutoAdoptHandled/)
  const adaptStart = editorSource.indexOf('async function onAdaptUpdated')
  const adaptEnd = editorSource.indexOf('async function querySplitAdaptTask', adaptStart)
  const adaptBlock = editorSource.slice(adaptStart, adaptEnd)
  assert.doesNotMatch(
    adaptBlock,
    /adoptSplitAdaptInline\(\)/,
    'the model result is reviewed; only the teacher clicks 同意修改 to adopt',
  )
  assert.match(editorSource, /data-d1="split-adapt-accept"/)
  const manualStart = editorSource.indexOf('async function manualSave')
  const manualBlock = editorSource.slice(
    manualStart,
    editorSource.indexOf('// -- conflict resolution', manualStart),
  )
  assert.match(manualBlock, /saveCurrent\(\{ adoptReviewedSplit: true \}\)/)
  const inlineStart = editorSource.indexOf('async function autoSaveInlineEdits')
  const inlineBlock = editorSource.slice(
    inlineStart,
    editorSource.indexOf('function onInlineInput', inlineStart),
  )
  assert.match(inlineBlock, /saveCurrent\(\{ adoptReviewedSplit: true \}\)/)
  assert.match(editorSource, /return saveCurrent\(\)/, 'bridge/leave saves keep the non-adopting default')
  assert.match(candidateSource, /adaptRequirementUnmetNow/)
  assert.match(candidateSource, /data-d1="adapt-requirement-warning"/)
  assert.match(candidateSource, /splitAdaptRequirementUnmet/)
  assert.match(editorSource, /splitRequirementNote/)
  assert.match(editorSource, /splitReviewReverted/)
  assert.match(editorSource, /splitStillWithoutAdaptation/)
  assert.match(editorSource, /data-d1="split-adapt-requirement"/)
  assert.match(editorSource, /data-d1="split-saved-without-adaptation"/)
  assert.match(editorSource, /splitFlow\?\.requirementUnmet/)
  assert.match(candidateSource, /adaptUsesNewRule/)
  assert.match(editorSource, /candidateAdaptProtocol\(detail\)/)
  assert.match(editorSource, /adaptNewRule/)
  assert.match(editorSource, /source_adapt_candidate_id/)
  assert.match(editorSource, /const sourceAdaptCandidateId = flow\.adaptNewRule/)
  assert.doesNotMatch(candidateSource, /adaptContractRequiresTeachingChange/)
  assert.doesNotMatch(editorSource, /adaptContractRequiresTeachingChange/)
  assert.doesNotMatch(editorSource, /contractVersion/)
  assert.doesNotMatch(candidateSource, /AI_ADAPT_REQUIREMENT|AI_ADAPT_UNCHANGED|adaptation_required/)
  assert.doesNotMatch(editorSource, /AI_ADAPT_REQUIREMENT|AI_ADAPT_UNCHANGED|adaptation_required/)
  ok('wiring: stage_v3/draft states are readable; only explicit save/direct-edit paths adopt')
}
async function main() {
  testPureMetadata()
  testPureRedlines()
  testReadAndAdoptionDtos()
  testSourceWiring()
  await testCounterexampleAdoptionDto()
  await testNoChangeAndCancel()
  await testEditingDuringPreviewWait()
  await testLegacyCandidateKeepsOldBehavior()
  await testAdaptRequirementHelpers()
  await testV3NoChangeIsIncomplete()
  await testV3TeacherEditBackToBaselineBlocksAdoption()
  await testStageV3ServerValidationReasonIsReadable()
  await testStageV2NoChangeKeepsHistoricalBehavior()
  await testManualSplitBaselineAndModelInputAreDistinct()
  await testV3SameTextDifferentLayoutIsUnmet()
  console.log(`daily-process-change: ${passed} checks passed`)
}

main().catch((err) => {
  console.error(err)
  process.exit(1)
})
