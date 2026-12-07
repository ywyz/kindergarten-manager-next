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
function tick() {
  return new Promise((resolve) => setTimeout(resolve, 0))
}
function wait(ms = 5) {
  return new Promise((resolve) => setTimeout(resolve, ms))
}
let uuidCounter = 0
function uuid() {
  uuidCounter += 1
  return `00000000-0000-4000-8000-${String(uuidCounter).padStart(12, '0')}`
}
class ApiError extends Error {
  constructor(status, message, code) {
    super(message)
    this.status = status
    this.code = code
  }
}
function clone(value) {
  return JSON.parse(JSON.stringify(value))
}
function content(overrides = {}) {
  return {
    activity_name: '',
    activity_form: '',
    activity_form_other: '',
    institution: '',
    class_name: '',
    child_count: '',
    organizer: '',
    recorder: '',
    activity_date: '',
    goals_original: '',
    goals_status: '',
    goals_adjustment: '',
    preparation_original: '',
    preparation_status: '',
    preparation_adjustment: '',
    process_original: '',
    process_adjustment: '',
    reason: '',
    lesson_original: '',
    lesson_revised: '',
    ...overrides,
  }
}
function loadCurriculum(client, fetchImpl) {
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
        return {
          isIndeterminate: (error) => {
            const status = error && error.status
            if (typeof status !== 'number') return false
            if (status === 0) return true
            if (error.code === 'AI_EXECUTOR_UNAVAILABLE') return false
            return status >= 500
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
    Blob,
    btoa,
    encodeURIComponent,
    decodeURIComponent,
    fetch: fetchImpl || (() => Promise.reject(new Error('unexpected fetch'))),
    crypto: { randomUUID: uuid },
    setTimeout,
    clearTimeout,
  })
  return module.exports
}

function makeClient() {
  const calls = []
  const client = {
    ApiError,
    pathSegment: (value) => encodeURIComponent(String(value)),
    sessionHeaders: () => ({ 'X-App-Session': 'session-token' }),
    getHandler: async () => {
      throw new Error('unexpected GET')
    },
    postHandler: async () => {
      throw new Error('unexpected POST')
    },
  }
  client.apiGet = async (url) => {
    calls.push({ method: 'GET', url })
    return client.getHandler(url)
  }
  client.apiPost = async (url, body) => {
    calls.push({ method: 'POST', url, body })
    return client.postHandler(url, body)
  }
  return { client, calls }
}
function messageStub() {
  const messages = []
  const message = (value) => messages.push(value)
  message.success = message
  message.warning = message
  message.error = message
  message.info = message
  message.messages = messages
  return message
}

function boxStub() {
  const box = { plan: [], confirm: null }
  box.confirm = async () => {
    const action = box.plan.shift()
    if (action === 'cancel' || action === 'close') throw action
  }
  return box
}

function loadSfc(relativePath, requireMap, props) {
  const file = path.join(d1Dir, relativePath)
  const source = fs.readFileSync(file, 'utf8')
  const { descriptor } = parse(source, { filename: file })
  const compiled = compileScript(descriptor, { id: relativePath }).content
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
      if (Object.prototype.hasOwnProperty.call(requireMap, spec)) {
        return requireMap[spec]
      }
      throw new Error(`unexpected import ${spec} from ${relativePath}`)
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
    crypto: { randomUUID: uuid },
  })
  const emitted = []
  const reactiveProps = vue.reactive(props)
  const state = module.exports.default.setup(reactiveProps, {
    expose: () => undefined,
    emit: (...args) => emitted.push(args),
  })
  return { state, emitted, mounted, unmounts, props: reactiveProps }
}
async function mountEditor({
  curriculum,
  client,
  props = {},
  box = boxStub(),
  messages = messageStub(),
}) {
  const built = loadSfc(
    'views/CurriculumEditorView.vue',
    {
      'element-plus': { ElMessage: messages, ElMessageBox: box },
      '../leave': {},
      './CurriculumExportDialog.vue': { default: {} },
      './CurriculumAiDialog.vue': { default: {} },
      '../components/RecordTasksDialog.vue': { default: {} },
      '../ai': {
        taskStatusLabel: (status) => `状态:${status}`,
        taskTypeLabel: (type) => `类型:${type}`,
      },
      '../curriculum': curriculum,
    },
    {
      recordId: 'rec-1',
      isNew: false,
      initialDefaults: null,
      frozen: false,
      disabled: false,
      profileEpoch: 1,
      ...props,
    },
  )
  for (const fn of built.mounted) fn()
  await tick()
  await wait(10)
  return { ...built, box, messages }
}

function bridgeOf(emitted) {
  const registration = emitted.find((args) => args[0] === 'register-editor')
  assert.ok(registration, 'editor must register a LeaveEditor')
  return registration[2]
}

function dialogModule({ word, conflict = (error) => error && error.status === 409 }) {
  return {
    blobToBase64: async () => 'YmFzZTY0',
    curriculumAppendixLabels: (list) =>
      list.map((item) =>
        item === 'original' ? '附教案：原稿' : '二次修改',
      ),
    curriculumErrorMessage: (error) =>
      (error && error.message) || String(error),
    fetchCurriculumWord: word,
    isCurriculumVersionConflict: conflict,
    newCurriculumRecordId: () => 'save-request-1',
  }
}

function mountDialog({ host, curriculum, preview, disabled = false }) {
  const messages = messageStub()
  const built = loadSfc(
    'views/CurriculumExportDialog.vue',
    {
      'element-plus': { ElMessage: messages },
      '../bridge': { hostGlobal: () => host },
      '../curriculum': curriculum,
    },
    { open: true, recordId: 'rec-1', preview, disabled },
  )
  return { ...built, messages }
}
// Normalization preserves pasted body text, newlines and numbering.
{
  const { client } = makeClient()
  const curriculum = loadCurriculum(client)
  const draft = curriculum.normalizeCurriculumContent({
    activity_name: '活动',
    process_original: '第一段\n1. 第二段\n2. 第三段',
    lesson_original: '　首行缩进\n编号（一）',
  })
  assert.equal(
    draft.process_original,
    '第一段\n1. 第二段\n2. 第三段',
  )
  assert.equal(draft.lesson_original, '　首行缩进\n编号（一）')
  assert.equal(draft.reason, '')
  assert.equal(curriculum.curriculumContentEquals(draft, clone(draft)), true)
  assert.equal(
    JSON.stringify(
      curriculum.curriculumValidationErrors({
        ...content(),
        child_count: '-1',
      }),
    ),
    JSON.stringify(['幼儿人数请填写非负整数']),
  )
  assert.equal(
    JSON.stringify(
      curriculum.curriculumValidationErrors({
        ...content(),
        activity_date: '2026-02-30',
      }),
    ),
    JSON.stringify(['活动时间请填写有效日期']),
  )
  const conflict = curriculum.curriculumConflicts({
    ...content(),
    goals_status: 'unchanged',
    goals_adjustment: '保留文字',
  })
  assert.equal(conflict.length, 1)
  assert.equal(conflict[0].key, 'goals')
  const kept = curriculum.applyCurriculumConflictChoice(
    {
      ...content(),
      goals_status: 'unchanged',
      goals_adjustment: '保留文字',
    },
    conflict[0],
    'keep',
  )
  assert.equal(kept.goals_status, 'adjusted')
  assert.equal(kept.goals_adjustment, '保留文字')
  const cleared = curriculum.applyCurriculumConflictChoice(
    {
      ...content(),
      goals_status: 'unchanged',
      goals_adjustment: '保留文字',
    },
    conflict[0],
    'clear',
  )
  assert.equal(cleared.goals_status, 'unchanged')
  assert.equal(cleared.goals_adjustment, '')
  ok('normalization, conflict and validation stay local')
}
// The client uses the agreed local paths and save payload.
{
  const { client, calls } = makeClient()
  const curriculum = loadCurriculum(client)
  client.getHandler = async (url) => {
    if (url === '/api/local/curriculum-deliberations') {
      return {
        records: [
          {
            id: 'rec 1',
            version: 2,
            activity_name: '活动',
            activity_date: '2026-11-09',
            updated_at: '2026-11-09T10:00:00',
          },
        ],
        defaults: { institution: '阳光幼儿园', activity_name: '默认' },
      }
    }
    if (url === '/api/local/curriculum-deliberations/rec-1') {
      return {
        id: 'rec-1',
        version: 3,
        content: { activity_name: '已存' },
        updated_at: '2026-11-09T10:00:00',
      }
    }
    if (
      url ===
      '/api/local/curriculum-deliberations/rec-1/export-preview?version=3'
    ) {
      return {
        id: 'rec-1',
        version: 3,
        activity_name: '已存',
        activity_date: '2026-11-09',
        missing: ['活动名称'],
        appendices: ['original', 'revised'],
      }
    }
    throw new Error(`unexpected GET ${url}`)
  }
  client.postHandler = async (url, body) => {
    assert.equal(
      url,
      '/api/local/curriculum-deliberations/rec-1/save',
    )
    assert.equal(
      JSON.stringify(body),
      JSON.stringify({
        expected_version: 3,
        content: content({ activity_name: '新' }),
        document: null,
      }),
    )
    return {
      id: 'rec-1',
      version: 4,
      content: body.content,
      updated_at: '2026-11-09T11:00:00',
    }
  }
  const listed = await curriculum.listCurriculumDeliberations()
  assert.equal(listed.records[0].id, 'rec 1')
  assert.equal(listed.defaults.institution, '阳光幼儿园')
  assert.equal(listed.defaults.goals_original, '')
  const record = await curriculum.getCurriculumDeliberation('rec-1')
  assert.equal(record.version, 3)
  assert.equal(record.content.activity_name, '已存')
  const saved = await curriculum.saveCurriculumDeliberation(
    'rec-1',
    3,
    content({ activity_name: '新' }),
  )
  assert.equal(saved.version, 4)
  const preview = await curriculum.previewCurriculumDeliberation('rec-1', 3)
  assert.equal(JSON.stringify(preview.missing), JSON.stringify(['活动名称']))
  assert.equal(
    JSON.stringify(preview.appendices),
    JSON.stringify(['original', 'revised']),
  )
  assert.equal(calls.filter((call) => call.method === 'POST').length, 1)
  ok('list/get/save/preview use the agreed paths and payload')
}
// The version-bound DOCX read keeps the session header and detects 409.
{
  const { client } = makeClient()
  const responses = []
  let fetched = null
  const curriculum = loadCurriculum(client, async (url, options) => {
    fetched = { url, options }
    return responses.shift()
  })
  responses.push({
    ok: true,
    status: 200,
    headers: {
      get: (name) =>
        name.toLowerCase() === 'content-disposition'
          ? 'attachment; filename="课程审议.docx"'
          : 'application/octet-stream',
    },
    json: async () => ({}),
    blob: async () => new Blob(['abc']),
  })
  const file = await curriculum.fetchCurriculumWord('rec-1', 3)
  assert.equal(
    fetched.url,
    '/api/local/curriculum-deliberations/rec-1/word?version=3',
  )
  assert.equal(fetched.options.headers['X-App-Session'], 'session-token')
  assert.equal(file.filename, '课程审议.docx')
  assert.equal(await file.blob.text(), 'abc')
  assert.equal(
    await curriculum.blobToBase64(new Blob(['abc'])),
    'YWJj',
  )
  responses.push({
    ok: false,
    status: 409,
    headers: { get: () => null },
    json: async () => ({
      error: { message: '版本已过期', code: 'VERSION_CONFLICT' },
    }),
    blob: async () => new Blob([]),
  })
  let conflict = null
  try {
    await curriculum.fetchCurriculumWord('rec-1', 2)
  } catch (error) {
    conflict = error
  }
  assert.equal(conflict.status, 409)
  assert.equal(curriculum.isCurriculumVersionConflict(conflict), true)
  assert.equal(curriculum.curriculumErrorMessage(conflict), '版本已过期')
  ok('word read uses the saved version and surfaces stale 409')
}
// The editor keeps the exact input through save, 409 and unknown results.
{
  const { client, calls } = makeClient()
  const curriculum = loadCurriculum(client)
  let server = {
    id: 'rec-1',
    version: 3,
    content: content({
      activity_name: '原活动',
      goals_original: '原目标',
    }),
    updated_at: '2026-11-09T10:00:00',
  }
  let saveImpl = null
  client.getHandler = async (url) => {
    if (url === '/api/local/curriculum-deliberations/rec-1') {
      return clone(server)
    }
    throw new Error(`unexpected GET ${url}`)
  }
  client.postHandler = async (url, body) => {
    if (saveImpl) return saveImpl(url, body)
    assert.equal(
      url,
      '/api/local/curriculum-deliberations/rec-1/save',
    )
    server = {
      id: 'rec-1',
      version: body.expected_version + 1,
      content: body.content,
      updated_at: '2026-11-09T11:00:00',
    }
    return clone(server)
  }
  const h = await mountEditor({ curriculum, client })
  const bridge = bridgeOf(h.emitted)
  assert.equal(h.state.loaded.value, true)
  assert.equal(h.state.form.value.activity_name, '原活动')
  assert.equal(h.state.version.value, 3)

  h.state.setField('activity_name', '新活动')
  assert.equal(bridge.isDirty(), true)
  assert.equal(await bridge.saveCurrent(), 'saved')
  assert.equal(h.state.version.value, 4)
  assert.equal(bridge.isDirty(), false)

  h.state.setField('process_original', '版本冲突保留输入')
  saveImpl = async () => {
    throw new ApiError(409, '版本冲突')
  }
  assert.equal(await bridge.saveCurrent(), 'conflict')
  assert.equal(h.state.form.value.process_original, '版本冲突保留输入')
  assert.equal(h.state.version.value, 4)
  assert.ok(h.state.conflictNotice.value.includes('版本冲突'))

  h.state.setField('reason', '未知保存保留输入')
  saveImpl = async () => {
    throw new ApiError(0, '网络异常')
  }
  assert.equal(await bridge.saveCurrent(), 'indeterminate')
  assert.ok(h.state.pendingUnknown.value)
  assert.equal(h.state.form.value.reason, '未知保存保留输入')
  saveImpl = null
  await h.state.retryUnknownSave()
  assert.equal(h.state.pendingUnknown.value, null)
  assert.equal(h.state.form.value.reason, '未知保存保留输入')
  assert.equal(h.state.baseline.value.reason, '未知保存保留输入')
  assert.equal(calls.filter((call) => call.method === 'POST').length, 4)
  ok('save, conflict and unknown keep the active input')
}
// Status/text conflicts need an explicit choice.
{
  const { client, calls } = makeClient()
  const curriculum = loadCurriculum(client)
  let server = {
    id: 'rec-1',
    version: 3,
    content: content({ activity_name: '活动' }),
    updated_at: '2026-11-09T10:00:00',
  }
  client.getHandler = async (url) => {
    if (url === '/api/local/curriculum-deliberations/rec-1') {
      return clone(server)
    }
    throw new Error(`unexpected GET ${url}`)
  }
  client.postHandler = async (url, body) => {
    assert.equal(
      url,
      '/api/local/curriculum-deliberations/rec-1/save',
    )
    server = {
      id: 'rec-1',
      version: body.expected_version + 1,
      content: body.content,
      updated_at: '2026-11-09T11:00:00',
    }
    return clone(server)
  }
  const h = await mountEditor({ curriculum, client })
  const bridge = bridgeOf(h.emitted)

  h.state.setField('goals_status', 'unchanged')
  h.state.setField('goals_adjustment', '保留的调整')
  const beforeConflict = calls.filter(
    (call) => call.method === 'POST',
  ).length
  assert.equal(await bridge.saveCurrent(), 'failed')
  assert.equal(h.state.form.value.goals_adjustment, '保留的调整')
  assert.equal(
    calls.filter((call) => call.method === 'POST').length,
    beforeConflict,
  )

  h.box.plan.push('confirm')
  await h.state.manualSave()
  let lastPost = calls.filter((call) => call.method === 'POST').at(-1)
  assert.equal(lastPost.body.content.goals_status, 'adjusted')
  assert.equal(lastPost.body.content.goals_adjustment, '保留的调整')

  h.state.setField('goals_status', 'unchanged')
  h.state.setField('goals_adjustment', '待清空')
  h.box.plan.push('cancel')
  await h.state.manualSave()
  assert.equal(h.state.form.value.goals_status, 'unchanged')
  assert.equal(h.state.form.value.goals_adjustment, '')
  lastPost = calls.filter((call) => call.method === 'POST').at(-1)
  assert.equal(lastPost.body.content.goals_adjustment, '')
  ok('conflict gate keeps text until the teacher explicitly chooses')
}
// Editing invalidates an already shown preview.
{
  const { client } = makeClient()
  const curriculum = loadCurriculum(client)
  let server = {
    id: 'rec-1',
    version: 3,
    content: content({ activity_name: '活动' }),
    updated_at: '2026-11-09T10:00:00',
  }
  client.getHandler = async (url) => {
    if (url === '/api/local/curriculum-deliberations/rec-1') {
      return clone(server)
    }
    if (
      url.startsWith(
        '/api/local/curriculum-deliberations/rec-1/export-preview',
      )
    ) {
      return {
        id: 'rec-1',
        version: server.version,
        activity_name: '活动',
        activity_date: '2026-11-09',
        missing: ['活动名称'],
        appendices: ['original'],
      }
    }
    throw new Error(`unexpected GET ${url}`)
  }
  client.postHandler = async (url, body) => {
    server = {
      id: 'rec-1',
      version: body.expected_version + 1,
      content: body.content,
      updated_at: '2026-11-09T11:00:00',
    }
    return clone(server)
  }
  const h = await mountEditor({ curriculum, client })
  h.state.setField('activity_name', '导出活动')
  await h.state.startExport()
  assert.equal(h.state.exportOpen.value, true)
  assert.equal(
    JSON.stringify(h.state.preview.value.missing),
    JSON.stringify(['活动名称']),
  )
  assert.equal(
    JSON.stringify(h.state.preview.value.appendices),
    JSON.stringify(['original']),
  )
  h.state.setField('reason', '预览后修改')
  await tick()
  assert.equal(h.state.preview.value, null)
  assert.equal(h.state.exportOpen.value, false)
  assert.equal(h.state.previewStale.value, true)
  ok('edits invalidate the shown preview')
}
// A delayed preview response cannot survive newer unsaved input.
{
  const { client } = makeClient()
  const curriculum = loadCurriculum(client)
  const server = {
    id: 'rec-1',
    version: 3,
    content: content({ activity_name: '活动' }),
    updated_at: '2026-11-09T10:00:00',
  }
  let resolvePreview = null
  let previewCalled = false
  client.getHandler = async (url) => {
    if (url === '/api/local/curriculum-deliberations/rec-1') {
      return clone(server)
    }
    if (
      url.startsWith(
        '/api/local/curriculum-deliberations/rec-1/export-preview',
      )
    ) {
      previewCalled = true
      return new Promise((resolve) => {
        resolvePreview = resolve
      })
    }
    throw new Error(`unexpected GET ${url}`)
  }
  const h = await mountEditor({ curriculum, client })
  const exporting = h.state.startExport()
  await tick()
  assert.equal(previewCalled, true)
  assert.equal(h.state.previewPending.value, true)
  h.state.setField('activity_name', '延迟期间输入')
  await tick()
  resolvePreview({
    id: 'rec-1',
    version: 3,
    activity_name: '旧名称',
    activity_date: '',
    missing: [],
    appendices: [],
  })
  await exporting
  assert.equal(h.state.preview.value, null)
  assert.equal(h.state.exportOpen.value, false)
  assert.equal(h.state.previewStale.value, true)
  assert.ok(
    h.messages.messages.some((message) =>
      String(message).includes('预览已失效'),
    ),
  )
  ok('delayed previews are discarded after newer input')
}
// Preview and Word 409 expose latest review before any overwrite.
{
  const { client, calls } = makeClient()
  const curriculum = loadCurriculum(client)
  const current = {
    id: 'rec-1',
    version: 3,
    content: content({ activity_name: '当前名称' }),
    updated_at: '2026-11-09T10:00:00',
  }
  const latest = {
    id: 'rec-1',
    version: 9,
    content: content({
      activity_name: '服务器新名称',
      goals_original: '服务器目标',
    }),
    updated_at: '2026-11-09T12:00:00',
  }
  let recordImpl = async () => clone(current)
  client.getHandler = async (url) => {
    if (url === '/api/local/curriculum-deliberations/rec-1') {
      return recordImpl()
    }
    if (
      url.startsWith(
        '/api/local/curriculum-deliberations/rec-1/export-preview',
      )
    ) {
      throw new ApiError(409, '版本冲突')
    }
    throw new Error(`unexpected GET ${url}`)
  }
  client.postHandler = async (url, body) => ({
    id: 'rec-1',
    version: body.expected_version + 1,
    content: body.content,
    updated_at: '2026-11-09T13:00:00',
  })
  const h = await mountEditor({ curriculum, client })
  const bridge = bridgeOf(h.emitted)

  await h.state.startExport()
  assert.equal(h.state.exportOpen.value, false)
  assert.ok(h.state.conflictNotice.value.includes('版本冲突'))
  assert.ok(h.state.actionError.value.includes('版本冲突'))
  h.state.onExportStale()
  assert.ok(h.state.conflictNotice.value.includes('版本冲突'))

  recordImpl = async () => clone(latest)
  const postsBefore = calls.filter(
    (call) => call.method === 'POST',
  ).length
  await h.state.refreshLatest()
  assert.equal(h.state.latestSnapshot.value.version, 9)
  assert.equal(h.state.form.value.activity_name, '当前名称')
  assert.equal(h.state.version.value, 3)
  assert.equal(
    calls.filter((call) => call.method === 'POST').length,
    postsBefore,
  )
  h.box.plan.push('confirm')
  await h.state.useLatestAsBase()
  assert.equal(h.state.version.value, 9)
  assert.equal(
    h.state.baseline.value.activity_name,
    '服务器新名称',
  )
  assert.equal(h.state.form.value.activity_name, '当前名称')
  assert.equal(h.state.latestSnapshot.value, null)
  assert.equal(
    calls.filter((call) => call.method === 'POST').length,
    postsBefore,
  )

  assert.equal(await bridge.saveCurrent(), 'saved')
  const lastPost = calls.filter((call) => call.method === 'POST').at(-1)
  assert.equal(lastPost.body.expected_version, 9)
  assert.equal(lastPost.body.content.activity_name, '当前名称')
  ok('409 offers review and explicit rebase without silent overwrite')
}
// A new draft uses GET defaults and creates version 1 on explicit save.
{
  const { client, calls } = makeClient()
  const curriculum = loadCurriculum(client)
  let savedBody = null
  client.getHandler = async (url) => {
    throw new Error(`new draft should not GET ${url}`)
  }
  client.postHandler = async (url, body) => {
    savedBody = { url, body }
    return {
      id: 'draft-1',
      version: 1,
      content: body.content,
      updated_at: '2026-11-09T10:00:00',
    }
  }
  const h = await mountEditor({
    curriculum,
    client,
    props: {
      recordId: 'draft-1',
      isNew: true,
      initialDefaults: content({
        institution: '阳光幼儿园',
        class_name: '中一班',
        child_count: '20',
      }),
    },
  })
  assert.equal(h.state.version.value, 0)
  assert.equal(h.state.persisted.value, false)
  assert.equal(h.state.form.value.institution, '阳光幼儿园')
  await h.state.manualSave()
  assert.equal(
    savedBody.url,
    '/api/local/curriculum-deliberations/draft-1/save',
  )
  assert.equal(savedBody.body.expected_version, 0)
  assert.equal(savedBody.body.content.child_count, '20')
  assert.equal(h.state.version.value, 1)
  assert.equal(h.state.persisted.value, true)
  assert.equal(calls.filter((call) => call.method === 'POST').length, 1)
  ok('new draft uses defaults and creates version 1 on explicit save')
}
async function mountAiDialog({
  curriculum,
  client,
  props = {},
  box = boxStub(),
  messages = messageStub(),
}) {
  const built = loadSfc(
    'views/CurriculumAiDialog.vue',
    {
      'element-plus': { ElMessage: messages, ElMessageBox: box },
      '../curriculum': curriculum,
      '../ai-inline-progress.vue': {
        __esModule: true,
        default: { props: ['items'], emits: ['action', 'close'], setup: () => () => null },
      },
    },
    {
      open: true,
      recordId: 'rec-1',
      mode: 'review',
      version: 3,
      content: content({ lesson_original: '原稿正文' }),
      document: null,
      profileEpoch: 1,
      defaultAgeGroup: 'middle',
      selection: null,
      disabled: false,
      ...props,
    },
  )
  return { ...built, box, messages }
}

const exportPreview = {
  id: 'rec-1',
  version: 4,
  activity_name: '活动',
  activity_date: '2026-11-09',
  missing: ['活动名称'],
  appendices: ['original', 'revised'],
}

// Missing fields are shown once and do not block native Save As.
{
  let savedPayload = null
  const host = {
    api: {
      save_docx: async (payload) => {
        savedPayload = payload
        return {
          status: 'saved',
          filename: '课程审议.docx',
          bytes: 12,
        }
      },
      get_save_result: async () => ({ status: 'saved' }),
    },
  }
  const d = mountDialog({
    host,
    curriculum: dialogModule({
      word: async () => ({
        blob: new Blob(['docx']),
        filename: '课程审议.docx',
      }),
    }),
    preview: exportPreview,
  })
  assert.equal(d.state.canSave.value, true)
  await d.state.nativeSave()
  assert.equal(savedPayload.request_id, 'save-request-1')
  assert.equal(savedPayload.filename, '课程审议.docx')
  assert.equal(savedPayload.payload_base64, 'YmFzZTY0')
  assert.ok(d.messages.messages.includes('文件已保存'))
  assert.ok(
    d.emitted.some(
      (args) => args[0] === 'update:open' && args[1] === false,
    ),
  )
  ok('missing fields allow native save and only saved reports 文件已保存')
}
// Canceling the native dialog never claims the file was saved.
{
  const host = {
    api: {
      save_docx: async () => ({ status: 'canceled' }),
      get_save_result: async () => ({ status: 'canceled' }),
    },
  }
  const d = mountDialog({
    host,
    curriculum: dialogModule({
      word: async () => ({
        blob: new Blob(['docx']),
        filename: '课程审议.docx',
      }),
    }),
    preview: exportPreview,
  })
  await d.state.nativeSave()
  assert.equal(d.state.phase.value, 'canceled')
  assert.equal(d.messages.messages.includes('文件已保存'), false)
  assert.ok(
    d.messages.messages.some((message) =>
      String(message).includes('已取消'),
    ),
  )
  ok('native cancellation does not report saved')
}
// A lost native reply is queried; only a terminal saved result reports 文件已保存.
{
  let queries = 0
  const host = {
    api: {
      save_docx: async () => {
        throw new Error('lost reply')
      },
      get_save_result: async () => {
        queries += 1
        return queries === 1
          ? { status: 'unknown' }
          : { status: 'saved', filename: '恢复.docx', bytes: 9 }
      },
    },
  }
  const d = mountDialog({
    host,
    curriculum: dialogModule({
      word: async () => ({
        blob: new Blob(['docx']),
        filename: '课程审议.docx',
      }),
    }),
    preview: exportPreview,
  })
  await d.state.nativeSave()
  assert.equal(d.state.unresolvedKind.value, 'unknown')
  assert.equal(d.state.nativeBusy.value, true)
  await d.state.queryLastResult()
  assert.equal(queries, 2)
  assert.ok(d.messages.messages.includes('文件已保存'))
  ok('unknown native result is queried before reporting saved')
}
// A stale version stops before the native bridge.
{
  let saveCalls = 0
  const host = {
    api: {
      save_docx: async () => {
        saveCalls += 1
        return { status: 'saved' }
      },
      get_save_result: async () => ({ status: 'saved' }),
    },
  }
  const d = mountDialog({
    host,
    curriculum: dialogModule({
      word: async () => {
        const error = new Error('版本冲突')
        error.status = 409
        throw error
      },
    }),
    preview: exportPreview,
  })
  await d.state.nativeSave()
  assert.equal(saveCalls, 0)
  assert.equal(d.state.phase.value, 'failed')
  assert.ok(d.emitted.some((args) => args[0] === 'stale'))
  assert.ok(
    d.emitted.some(
      (args) => args[0] === 'update:open' && args[1] === false,
    ),
  )
  ok('stale Word 409 never opens native save')
}
// Closing before the Word read returns cannot trigger native Save As.
{
  let resolveWord = null
  const word = new Promise((resolve) => {
    resolveWord = resolve
  })
  let saveCalls = 0
  const host = {
    api: {
      save_docx: async () => {
        saveCalls += 1
        return { status: 'saved' }
      },
      get_save_result: async () => ({ status: 'saved' }),
    },
  }
  const d = mountDialog({
    host,
    curriculum: dialogModule({ word: () => word }),
    preview: exportPreview,
  })
  const saving = d.state.nativeSave()
  await tick()
  assert.equal(d.state.generating.value, true)
  d.state.close()
  assert.equal(
    d.emitted.some(
      (args) => args[0] === 'update:open' && args[1] === false,
    ),
    false,
  )
  assert.ok(
    d.messages.messages.some((message) =>
      String(message).includes('尚未完成'),
    ),
  )
  d.props.open = false
  await tick()
  resolveWord({
    blob: new Blob(['docx']),
    filename: '课程审议.docx',
  })
  await saving
  assert.equal(saveCalls, 0)
  assert.equal(d.state.generating.value, false)
  ok('closing before the Word read cannot open native save')
}
// Module-nav entry and shell wiring stay present.
{
  const app = fs.readFileSync(path.join(d1Dir, 'App.vue'), 'utf8')
  assert.match(app, /data-d1="module-nav-curriculum"/)
  assert.match(app, /goModule\('curriculum'\)/)
  assert.match(app, /CurriculumPlansView/)
  assert.match(app, /CurriculumEditorView/)
  assert.match(app, /@open-curriculum="openCurriculumFromWorkbench"/)
  assert.match(app, /curriculumEditorBusy/)
  const editor = fs.readFileSync(
    path.join(d1Dir, 'views/CurriculumEditorView.vue'),
    'utf8',
  )
  assert.match(editor, /data-d1="curriculum-latest-review"/)
  assert.match(editor, /data-d1="curriculum-use-latest-base"/)
  assert.match(editor, /data-d1="curriculum-ai-generate"/)
  assert.match(editor, /data-d1="curriculum-ai-edit-selection"/)
  assert.match(editor, /data-curriculum-field="lesson_original"/)
  const originalCard = editor.indexOf(
    'data-d1="curriculum-lesson-original-card"',
  )
  const reviewCard = editor.indexOf('data-d1="curriculum-ai-review"')
  const goalsCard = editor.indexOf('data-d1="curriculum-goals-original"')
  const revisedCard = editor.indexOf(
    'data-d1="curriculum-lesson-revised-card"',
  )
  assert.ok(
    originalCard >= 0 &&
      goalsCard > originalCard &&
      reviewCard > goalsCard &&
      revisedCard > reviewCard,
    'curriculum order: original -> adjustment -> split/review/edit suggestion -> revised',
  )
  const aiDialog = fs.readFileSync(
    path.join(d1Dir, 'views/CurriculumAiDialog.vue'),
    'utf8',
  )
  assert.match(aiDialog, /data-d1="curriculum-ai-questions"/)
  assert.match(aiDialog, /data-d1="curriculum-ai-adopt-reason"/)
  assert.match(aiDialog, /data-d1="curriculum-ai-stale"/)
  assert.match(aiDialog, /data-d1="curriculum-ai-drafts"/)
  assert.match(aiDialog, /data-d1="curriculum-ai-document"/)
  assert.match(editor, /data-d1="curriculum-ai-edit-whole"/)
  const dialog = fs.readFileSync(
    path.join(d1Dir, 'views/CurriculumExportDialog.vue'),
    'utf8',
  )
  assert.match(dialog, /data-d1="curriculum-export-missing"/)
  assert.match(dialog, /missing\.join/)
  const packageJson = JSON.parse(
    fs.readFileSync(path.join(d1Dir, '../../package.json'), 'utf8'),
  )
  assert.ok(
    packageJson.scripts['test:d1'].includes('d1.curriculum.test.mjs'),
  )
  ok('workbench entry, routes and native preview wiring are present')
}


// AI selection uses JS UTF-16 ranges and patches never touch the header.
{
  const { client } = makeClient()
  const curriculum = loadCurriculum(client)
  const emoji = '🙂a🙂b'
  const captured = curriculum.captureCurriculumSelection(
    content({ process_original: emoji }),
    'process_original',
    2,
    3,
  )
  assert.equal(captured.error, '')
  assert.equal(captured.selection.text, 'a')
  assert.equal(captured.selection.start, 2)
  assert.equal(captured.selection.end, 3)
  assert.match(
    curriculum.validateCurriculumSelection(
      content({ process_original: '🙂A🙂b' }),
      captured.selection,
    ),
    /不一致/,
  )
  const whole = curriculum.wholeCurriculumSelection(
    content({ process_original: emoji }),
    'process_original',
  )
  assert.equal(whole.start, 0)
  assert.equal(whole.end, emoji.length)

  const patched = curriculum.applyCurriculumAiPatch(
    content({
      goals_original: '原目标',
      goals_status: '',
      goals_adjustment: '',
      preparation_original: '原准备',
      preparation_status: 'adjusted',
    }),
    {
      activity_name: '表头',
      goals_adjustment: '新目标调整',
      preparation_status: 'adjusted',
      unknown_field: '忽略',
    },
  )
  assert.equal(
    JSON.stringify(patched.ignoredHeaderFields),
    JSON.stringify(['activity_name']),
  )
  assert.equal(patched.content.activity_name, '')
  assert.equal(patched.content.goals_status, 'adjusted')
  assert.equal(patched.content.preparation_status, 'adjusted')
  ok('emoji selection and header-safe AI patch')
}

// A reason-only or process-only patch never changes unrelated statuses.
{
  const { client } = makeClient()
  const curriculum = loadCurriculum(client)
  const base = content({
    goals_original: '原目标',
    goals_status: 'unchanged',
    goals_adjustment: '老师待核对的调整',
    preparation_original: '原准备',
    preparation_status: 'adjusted',
    preparation_adjustment: '准备调整',
    process_original: '原过程',
    reason: '原理由',
  })
  const reasonOnly = curriculum.applyCurriculumAiPatch(base, {
    reason: '新理由',
  })
  assert.equal(reasonOnly.content.goals_status, 'unchanged')
  assert.equal(reasonOnly.content.preparation_status, 'adjusted')
  assert.equal(reasonOnly.content.goals_adjustment, '老师待核对的调整')
  assert.equal(
    JSON.stringify(reasonOnly.entries.map((entry) => entry.field)),
    JSON.stringify(['reason']),
  )
  const processOnly = curriculum.applyCurriculumAiPatch(base, {
    process_original: '新过程',
  })
  assert.equal(processOnly.content.goals_status, 'unchanged')
  assert.equal(processOnly.content.preparation_status, 'adjusted')
  assert.equal(
    JSON.stringify(processOnly.entries.map((entry) => entry.field)),
    JSON.stringify(['process_original']),
  )
  const cleared = curriculum.applyCurriculumAiPatch(
    content({
      goals_original: '原目标',
      goals_status: 'adjusted',
      goals_adjustment: '原调整',
    }),
    { goals_adjustment: '' },
  )
  assert.equal(cleared.content.goals_status, 'unchanged')
  assert.equal(
    JSON.stringify(cleared.entries.map((entry) => entry.field)),
    JSON.stringify(['goals_status', 'goals_adjustment']),
  )
  const explicit = curriculum.applyCurriculumAiPatch(
    content({
      goals_original: '原目标',
      goals_status: 'adjusted',
      goals_adjustment: '原调整',
    }),
    { goals_adjustment: '新调整', goals_status: 'unchanged' },
  )
  assert.equal(explicit.content.goals_status, 'unchanged')
  assert.equal(
    JSON.stringify(explicit.entries.map((entry) => entry.field)),
    JSON.stringify(['goals_status', 'goals_adjustment']),
  )
  ok('reason/process-only patches preserve status; status changes are previewed')
}
// AI bodies keep the selected UTF-16 range and the review split identity.
{
  const { client } = makeClient()
  const curriculum = loadCurriculum(client)
  const emoji = '🙂a🙂b'
  const captured = curriculum.captureCurriculumSelection(
    content({ process_original: emoji }),
    'process_original',
    2,
    3,
  )
  const editBody = curriculum.buildCurriculumAiEditBody({
    requestId: 'req-edit',
    version: 3,
    content: content({ process_original: emoji }),
    document: { version: 1 },
    ageGroup: 'middle',
    instruction: '把 a 改成 A',
    selection: captured.selection,
  })
  assert.equal(editBody.kind, 'edit')
  assert.equal(editBody.instruction, '把 a 改成 A')
  assert.equal(editBody.selection.start, 2)
  assert.equal(editBody.selection.end, 3)
  assert.equal(editBody.selection.text, 'a')

  const reviewBody = curriculum.buildCurriculumAiReviewBody({
    requestId: 'req-review',
    version: 3,
    content: content(),
    document: null,
    splitTaskId: 'split-1',
    resolutions: [{ id: 'q1', section: 'process' }],
    instruction: '本次意见',
  })
  assert.equal(reviewBody.split_task_id, 'split-1')
  assert.equal(reviewBody.instruction, '本次意见')
  assert.equal(
    JSON.stringify(reviewBody.resolutions),
    JSON.stringify([{ id: 'q1', section: 'process' }]),
  )

  const snapshot = curriculum.captureCurriculumAiSnapshot({
    recordId: 'rec-1',
    version: 3,
    content: content({ goals_original: '目标' }),
    document: { version: 1 },
    profileEpoch: 1,
  })
  assert.equal(
    curriculum.curriculumAiSnapshotEquals(
      snapshot,
      curriculum.captureCurriculumAiSnapshot({
        recordId: 'rec-1',
        version: 3,
        content: content({ goals_original: '目标' }),
        document: { version: 1 },
        profileEpoch: 1,
      }),
    ),
    true,
  )
  assert.equal(
    curriculum.curriculumAiSnapshotEquals(
      snapshot,
      curriculum.captureCurriculumAiSnapshot({
        recordId: 'rec-1',
        version: 3,
        content: content({ goals_original: '目标变了' }),
        document: { version: 1 },
        profileEpoch: 1,
      }),
    ),
    false,
  )
  ok('AI edit/review bodies and snapshots')
}
// Review questions block review submission until every attribution is confirmed.
{
  const { client, calls } = makeClient()
  const curriculum = loadCurriculum(client)
  const reviewBodies = []
  client.postHandler = async (url, body) => {
    assert.equal(
      url,
      '/api/local/curriculum-deliberations/rec-1/ai/tasks',
    )
    if (body.kind === 'split') {
      return {
        id: 'split-1',
        status: 'succeeded',
        reason: null,
        candidate: {
          kind: 'split',
          patch: { goals_original: '整理后的目标' },
          document: null,
          questions: [
            {
              id: 'q1',
              source_id: 's1',
              quote: '这段原文',
              question: '这段属于哪里？',
              section: null,
            },
          ],
          status: 'proposed',
          reason_suggestion: '',
        },
      }
    }
    if (body.kind === 'review') {
      reviewBodies.push(body)
      return {
        id: 'review-1',
        status: 'succeeded',
        reason: null,
        candidate: {
          kind: 'review',
          patch: {
            lesson_original: '整理后的全文',
            lesson_revised: '二次稿全文',
            goals_adjustment: 'AI 调整',
            reason: '建议说明调整理由',
          },
          document: { version: 1, sections: ['goals'] },
          questions: [
            {
              id: 'rq1',
              source_id: 's1',
              quote: '核对原文',
              question: '请核对目标',
              section: 'goals',
            },
          ],
          status: 'proposed',
          reason_suggestion: '',
        },
      }
    }
    throw new Error(`unexpected kind ${body.kind}`)
  }
  const d = await mountAiDialog({ curriculum, client })
  assert.equal(d.state.ageGroup.value, 'middle')
  await d.state.submitSplit()
  assert.equal(d.state.stage.value, 'questions')
  assert.equal(d.state.questions.value.length, 1)
  const before = reviewBodies.length
  await d.state.continueReview()
  assert.equal(reviewBodies.length, before)
  assert.match(d.state.errorText.value, /归属/)
  d.state.setResolution('q1', 'process')
  await d.state.continueReview()
  assert.equal(reviewBodies.length, before)
  assert.match(d.state.errorText.value, /核对此项归属/)
  d.state.setQuestionConfirmed('q1', true)
  await d.state.continueReview()
  assert.equal(reviewBodies.length, before + 1)
  assert.equal(reviewBodies[0].split_task_id, 'split-1')
  assert.equal(
    JSON.stringify(reviewBodies[0].resolutions),
    JSON.stringify([{ id: 'q1', section: 'process' }]),
  )
  assert.equal(d.state.stage.value, 'candidate')
  assert.equal(
    d.state.candidate.value.patch.reason,
    '建议说明调整理由',
  )
  assert.equal(d.state.candidate.value.reason_suggestion, '')
  assert.equal(
    d.state.candidateResultContent.value.lesson_original,
    '整理后的全文',
  )
  assert.equal(
    d.state.candidateResultContent.value.lesson_revised,
    '二次稿全文',
  )
  assert.ok(
    d.state.candidatePreview.value.entries.some(
      (entry) => entry.field === 'reason',
    ),
  )
  d.state.adoptCandidate('patch')
  d.state.adoptCandidate('reason')
  const adoptEmits = d.emitted.filter((args) => args[0] === 'adopt')
  assert.equal(adoptEmits.length, 1)
  assert.equal(adoptEmits[0][1].mode, 'patch')
  assert.equal(
    adoptEmits[0][1].patch.reason,
    '建议说明调整理由',
  )
  assert.equal(adoptEmits[0][1].reasonSuggestion, '')
  d.props.content = {
    ...d.props.content,
    process_original: '老师正在改的内容',
  }
  await tick()
  assert.equal(d.state.stale.value, true)
  const emitsBefore = d.emitted.filter((args) => args[0] === 'adopt').length
  d.state.adoptCandidate('patch')
  assert.equal(
    d.emitted.filter((args) => args[0] === 'adopt').length,
    emitsBefore,
  )
  assert.ok(d.state.candidate.value)
  assert.match(d.state.errorText.value, /当前输入已变化/)
  assert.equal(d.state.questions.value[0].quote, '这段原文')
  assert.equal(
    d.state.splitCandidate.value.patch.goals_original,
    '整理后的目标',
  )
  ok('AI review blocks questions, separates reason, and keeps stale candidate')
}
// A second-stage review failure keeps questions/resolutions and manual retry
// resends the retained review body instead of restarting the split flow.
{
  const { client } = makeClient()
  const curriculum = loadCurriculum(client)
  const reviewBodies = []
  let reviewAttempt = 0
  client.postHandler = async (url, body) => {
    if (body.kind === 'split') {
      return {
        id: 'split-2',
        status: 'succeeded',
        reason: null,
        candidate: {
          kind: 'split',
          patch: { goals_original: '整理后的目标' },
          document: null,
          questions: [
            { id: 'q1', source_id: 's1', quote: '原文', question: '归属？', section: null },
          ],
          status: 'proposed',
          reason_suggestion: '',
        },
      }
    }
    reviewBodies.push(body)
    reviewAttempt += 1
    if (reviewAttempt === 1) {
      return { id: 'review-fail', status: 'failed', reason: 'candidate_contract_invalid', candidate: null }
    }
    return {
      id: 'review-retry',
      status: 'succeeded',
      reason: null,
      candidate: {
        kind: 'review',
        patch: { goals_adjustment: '重试成功' },
        document: null,
        questions: [],
        status: 'proposed',
        reason_suggestion: '',
      },
    }
  }
  const d = await mountAiDialog({ curriculum, client })
  await d.state.submitSplit()
  d.state.setResolution('q1', 'goals')
  d.state.setQuestionConfirmed('q1', true)
  await d.state.continueReview()
  await tick()
  assert.equal(d.state.task.value.status, 'failed')
  assert.equal(d.state.stage.value, 'questions', 'the question stage is preserved on failure')
  assert.equal(d.state.questions.value.length, 1)
  assert.equal(d.state.resolutions.value.q1, 'goals')
  assert.equal(d.state.confirmedQuestions.value.q1, true)
  const firstBody = reviewBodies[0]
  await d.state.retryInlineTask()
  await tick()
  assert.equal(reviewBodies.length, 2, 'manual retry sends one retained review request')
  assert.notEqual(reviewBodies[1].request_id, firstBody.request_id, 'manual retry uses a fresh request id')
  assert.equal(reviewBodies[1].split_task_id, firstBody.split_task_id)
  assert.equal(JSON.stringify(reviewBodies[1].resolutions), JSON.stringify(firstBody.resolutions))
  assert.equal(d.state.stage.value, 'candidate')
  assert.equal(d.state.candidate.value.patch.goals_adjustment, '重试成功')
  ok('AI second-stage failure preserves questions and manual retry resumes the same review input')
}

// An edit task submits the exact emoji-aware UTF-16 selection.
{
  const { client } = makeClient()
  const curriculum = loadCurriculum(client)
  let editBody = null
  client.postHandler = async (url, body) => {
    editBody = body
    return {
      id: 'edit-1',
      status: 'succeeded',
      reason: null,
      candidate: {
        kind: 'edit',
        patch: { process_original: '🙂a🙂b 改' },
        document: { version: 1 },
        questions: [],
        status: 'proposed',
        reason_suggestion: '独立理由',
      },
    }
  }
  const emoji = '🙂a🙂b'
  const d = await mountAiDialog({
    curriculum,
    client,
    props: {
      mode: 'edit',
      content: content({ process_original: emoji }),
      selection: {
        field: 'process_original',
        start: 2,
        end: 3,
        text: 'a',
      },
    },
  })
  d.state.instruction.value = '把 a 改成 A'
  await d.state.submitEdit()
  assert.equal(editBody.kind, 'edit')
  assert.equal(editBody.selection.start, 2)
  assert.equal(editBody.selection.end, 3)
  assert.equal(editBody.selection.text, 'a')
  assert.equal(editBody.instruction, '把 a 改成 A')
  assert.equal(d.state.stage.value, 'candidate')
  assert.equal(
    d.state.candidate.value.patch.process_original,
    '🙂a🙂b 改',
  )
  assert.equal(d.state.candidate.value.reason_suggestion, '独立理由')
  await tick()
  const adoptEmits = d.emitted.filter((args) => args[0] === 'adopt')
  assert.equal(adoptEmits.length, 1, 'a successful teacher-started edit auto-applies once')
  assert.equal(adoptEmits[0][1].mode, 'both')
  assert.equal(adoptEmits[0][1].patch.process_original, '🙂a🙂b 改')
  assert.equal(adoptEmits[0][1].reasonSuggestion, '独立理由')
  ok('AI edit submits exact emoji UTF-16 selection and auto-applies patch with its reason')
}
// Unknown acceptance keeps the requester and only explicit same-id retry runs.
{
  const { client } = makeClient()
  const curriculum = loadCurriculum(client)
  const bodies = []
  let postCount = 0
  client.postHandler = async (url, body) => {
    bodies.push(body)
    postCount += 1
    if (postCount === 1) throw new ApiError(0, 'unknown')
    return {
      id: 'split-1',
      status: 'failed',
      reason: 'provider_error',
      candidate: null,
    }
  }
  const d = await mountAiDialog({ curriculum, client })
  await d.state.submitSplit()
  assert.equal(postCount, 1)
  assert.ok(d.state.pendingSubmit.value)
  assert.equal(
    d.state.pendingSubmit.value.body.request_id,
    bodies[0].request_id,
  )
  await tick()
  assert.equal(postCount, 1)
  await d.state.retryPendingSubmit()
  assert.equal(postCount, 2)
  assert.equal(bodies[1].request_id, bodies[0].request_id)
  assert.equal(d.state.pendingSubmit.value, null)
  ok('unknown acceptance keeps request id and never auto-resends')
}
// A late task status after reset cannot apply a candidate.
{
  const { client } = makeClient()
  const curriculum = loadCurriculum(client)
  let resolveTask = null
  client.postHandler = async () => ({
    id: 'task-late',
    status: 'pending',
    reason: null,
    candidate: null,
  })
  client.getHandler = async () =>
    new Promise((resolve) => {
      resolveTask = resolve
    })
  const d = await mountAiDialog({ curriculum, client })
  await d.state.submitSplit()
  assert.equal(d.state.task.value.status, 'pending')
  const query = d.state.queryTask()
  await tick()
  assert.equal(d.state.polling.value, true)
  d.state.reset()
  resolveTask({
    id: 'task-late',
    status: 'succeeded',
    reason: null,
    candidate: {
      kind: 'split',
      patch: { goals_original: '迟到候选' },
      document: null,
      questions: [],
      status: 'proposed',
      reason_suggestion: '',
    },
  })
  await query
  assert.equal(d.state.candidate.value, null)
  assert.equal(d.state.stage.value, 'config')
  ok('late task status after reset cannot apply a candidate')
}
// Inline progress shows only the matching provider-returned displayable
// reasoning, marks absent/truncated states and never requires 查看候选.
{
  const { client } = makeClient()
  const curriculum = loadCurriculum(client)
  client.getHandler = async () => {
    throw new Error('no progress fetch is expected in this check')
  }
  const d = await mountAiDialog({ curriculum, client })
  d.state.lastTaskId.value = 'task-r'
  d.state.lastKind.value = 'review'
  d.state.task.value = {
    id: 'task-r',
    status: 'failed',
    reason: 'provider_error',
    execution: { id: 'exec-r', generation: 1, attempt_no: 2 },
  }
  d.state.progress.value = {
    available: true,
    task_id: 'task-r',
    execution_id: 'exec-r',
    attempt_id: 'attempt-r',
    attempt_no: 2,
    seq: 4,
    phase: 'failed',
    elapsed_ms: 1200,
    last_data_age_ms: null,
    reasoning: '实际返回的思考过程',
    content_chars: 0,
    truncated: true,
  }
  let item = d.state.inlineItems.value[0]
  assert.equal(d.state.progressVisible.value, true)
  assert.equal(item.reasoning, '实际返回的思考过程')
  assert.equal(item.reasoningTruncated, true)
  assert.equal(item.reasoningUnavailable, undefined)
  assert.equal(
    item.actions.some((action) => action.label.includes('查看候选')),
    false,
  )

  d.state.progress.value = {
    ...d.state.progress.value,
    reasoning: '',
    truncated: false,
  }
  item = d.state.inlineItems.value[0]
  assert.equal(item.reasoning, undefined)
  assert.equal(item.reasoningUnavailable, true)

  // The backend's explicit unavailable projection omits reasoning entirely.
  d.state.progress.value = {
    available: false,
    task_id: 'task-r',
    execution_id: 'exec-r',
    attempt_no: 2,
    seq: 0,
    phase: 'unavailable',
  }
  item = d.state.inlineItems.value[0]
  assert.equal(item.reasoning, undefined)
  assert.equal(item.reasoningUnavailable, true)

  // A new execution/attempt clears the old text before any new GET resolves.
  d.state.progress.value = {
    ...d.state.progress.value,
    reasoning: '旧尝试文字',
    available: true,
  }
  d.state.handleTask(
    {
      id: 'task-r',
      status: 'failed',
      reason: 'provider_error',
      execution: { id: 'exec-r2', generation: 2, attempt_no: 3 },
    },
    'review',
    0,
  )
  assert.equal(d.state.progress.value, null)
  assert.equal(d.state.inlineItems.value[0].reasoning, undefined)

  // A same-execution retry wait is still pre-attempt: old text never shows.
  d.state.task.value = {
    id: 'task-r',
    status: 'failed',
    reason: 'provider_error',
    execution: { id: 'exec-r2', generation: 2, attempt_no: 3 },
  }
  d.state.progress.value = {
    available: true,
    task_id: 'task-r',
    execution_id: 'exec-r2',
    attempt_id: 'attempt-r2',
    attempt_no: 3,
    seq: 5,
    phase: 'failed',
    elapsed_ms: 900,
    last_data_age_ms: null,
    reasoning: '旧的重试前文字',
    content_chars: 0,
    truncated: false,
  }
  d.state.handleTask(
    {
      id: 'task-r',
      status: 'retry_wait',
      reason: null,
      execution: { id: 'exec-r2', generation: 2, attempt_no: 3 },
    },
    'review',
    0,
  )
  assert.equal(d.state.progress.value.reasoning, '')
  assert.equal(d.state.progress.value.available, false)
  assert.equal(d.state.inlineItems.value[0].reasoning, undefined)
  d.state.reset()
  ok('curriculum inline progress carries actual reasoning, absent state and no stale attempt text')
}
// Editor adoption applies patch+document locally, rejects header changes,
// keeps reason separate, and writes document only on explicit save.
{
  const { client, calls } = makeClient()
  const curriculum = loadCurriculum(client)
  let server = {
    id: 'rec-1',
    version: 3,
    content: content({ activity_name: '活动', goals_original: '原目标' }),
    document: { version: 1, sections: ['goals'] },
    updated_at: '2026-11-10T10:00:00',
  }
  let saveBody = null
  client.getHandler = async (url) => {
    if (url === '/api/local/curriculum-deliberations/rec-1') {
      return clone(server)
    }
    throw new Error(`unexpected GET ${url}`)
  }
  client.postHandler = async (url, body) => {
    assert.ok(
      url.endsWith('/api/local/curriculum-deliberations/rec-1/save'),
    )
    saveBody = body
    server = {
      id: 'rec-1',
      version: body.expected_version + 1,
      content: body.content,
      document: body.document,
      updated_at: '2026-11-10T11:00:00',
    }
    return clone(server)
  }
  const h = await mountEditor({ curriculum, client })
  assert.equal(
    JSON.stringify(h.state.document.value),
    JSON.stringify({ version: 1, sections: ['goals'] }),
  )
  assert.equal(h.state.isDirty.value, false)
  const snapshot = curriculum.captureCurriculumAiSnapshot({
    recordId: 'rec-1',
    version: h.state.version.value,
    content: h.state.form.value,
    document: h.state.document.value,
    profileEpoch: 1,
  })
  const postsBefore = calls.filter((call) => call.method === 'POST').length
  h.state.onAiAdopt({
    mode: 'patch',
    patch: { activity_name: '表头', goals_adjustment: 'AI 调整' },
    document: { version: 2 },
    reasonSuggestion: '独立理由',
    snapshot,
  })
  assert.match(h.state.actionError.value, /表头/)
  assert.equal(
    calls.filter((call) => call.method === 'POST').length,
    postsBefore,
  )
  h.state.onAiAdopt({
    mode: 'patch',
    patch: {
      goals_adjustment: 'AI 调整',
    },
    document: { version: 2 },
    reasonSuggestion: '独立理由',
    snapshot,
  })
  assert.equal(h.state.form.value.goals_status, 'adjusted')
  assert.equal(
    JSON.stringify(h.state.document.value),
    JSON.stringify({ version: 2 }),
  )
  assert.equal(h.state.form.value.reason, '')
  assert.equal(h.state.isDirty.value, true)
  assert.equal(
    calls.filter((call) => call.method === 'POST').length,
    postsBefore,
  )

  const afterPatch = curriculum.captureCurriculumAiSnapshot({
    recordId: 'rec-1',
    version: h.state.version.value,
    content: h.state.form.value,
    document: h.state.document.value,
    profileEpoch: 1,
  })
  h.state.onAiAdopt({
    mode: 'reason',
    patch: {},
    document: null,
    reasonSuggestion: '独立理由',
    snapshot: afterPatch,
  })
  assert.equal(h.state.form.value.reason, '独立理由')
  assert.equal(
    JSON.stringify(h.state.document.value),
    JSON.stringify({ version: 2 }),
  )

  const stale = curriculum.captureCurriculumAiSnapshot({
    recordId: 'rec-1',
    version: h.state.version.value,
    content: h.state.form.value,
    document: h.state.document.value,
    profileEpoch: 1,
  })
  h.state.setField('process_original', '老师输入')
  h.state.onAiAdopt({
    mode: 'patch',
    patch: { goals_original: '不应覆盖' },
    document: null,
    reasonSuggestion: '',
    snapshot: stale,
  })
  assert.equal(h.state.form.value.goals_original, '原目标')
  assert.match(h.state.actionError.value, /当前输入已变化/)

  assert.equal(await bridgeOf(h.emitted).saveCurrent(), 'saved')
  assert.equal(
    JSON.stringify(saveBody.document),
    JSON.stringify({ version: 2 }),
  )
  assert.equal(saveBody.content.reason, '独立理由')
  assert.equal(saveBody.content.process_original, '老师输入')
  ok('AI adoption applies local patch/document, keeps reason separate and rejects stale')
}
{
  const curriculum = loadCurriculum(makeClient())
  const base = content({
    goals_original: '活动目标\n观察比较桥面',
    goals_status: 'adjusted',
    goals_adjustment: '活动目标\n用同一距离比较桥面',
    preparation_original: '活动准备\n卡纸、积木',
    preparation_status: 'adjusted',
    preparation_adjustment: '活动准备\n加上定位线和记录卡',
    process_original: '活动过程\n一、试搭\n二、比较',
    process_adjustment: '活动过程\n一、试搭\n二、在同一距离比较',
    lesson_original:
      '活动目标\n观察比较桥面\n活动准备\n卡纸、积木\n活动过程\n一、试搭\n二、比较\n安全提示\n远离桌边',
    reason: '统一距离，便于比较。',
  })
  const document = {
    original: {
      blocks: [
        { section: 'goals', kind: 'heading', text: '活动目标' },
        { section: 'goals', kind: 'body', text: '观察比较桥面' },
        { section: 'preparation', kind: 'heading', text: '活动准备' },
        { section: 'preparation', kind: 'body', text: '卡纸、积木' },
        { section: 'process', kind: 'heading', text: '活动过程' },
        { section: 'process', kind: 'body', text: '一、试搭' },
        { section: 'process', kind: 'body', text: '二、比较' },
        { section: 'other', kind: 'heading', text: '安全提示' },
        { section: 'other', kind: 'body', text: '远离桌边' },
      ],
    },
  }
  const revised = curriculum.composeCurriculumRevised(base, document)
  assert.match(revised, /用同一距离比较桥面/)
  assert.match(revised, /加上定位线和记录卡/)
  assert.match(revised, /在同一距离比较/)
  assert.match(revised, /安全提示/)
  assert.match(revised, /远离桌边/)
  assert.doesNotMatch(revised, /观察比较桥面/)
  assert.doesNotMatch(revised, /卡纸、积木/)
  assert.doesNotMatch(revised, /二、比较/)
  assert.doesNotMatch(revised, /原稿：/)
  ok('structured revision replaces sections in place and keeps other lesson text')
}

{
  const curriculum = loadCurriculum(makeClient())
  const base = content({
    preparation_original: '活动准备\n卡纸、积木',
    preparation_status: 'adjusted',
    preparation_adjustment: '活动准备\n加上定位线和记录卡',
    process_original: '活动过程\n一、试搭\n二、比较',
    process_adjustment: '活动过程\n一、试搭\n二、在同一距离比较',
    lesson_original:
      '活动目标\n观察比较桥面\n\n活动准备\n卡纸、积木\n\n活动过程\n一、试搭\n二、比较\n\n安全提示\n远离桌边',
  })
  const revised = curriculum.composeCurriculumRevised(base)
  assert.match(revised, /活动目标\n观察比较桥面/)
  assert.match(revised, /加上定位线和记录卡/)
  assert.match(revised, /在同一距离比较/)
  assert.match(revised, /安全提示\n远离桌边/)
  assert.doesNotMatch(revised, /卡纸、积木/)
  assert.doesNotMatch(revised, /二、比较/)
  ok('unique legacy paragraphs are replaced without duplicating the original')
}

{
  const curriculum = loadCurriculum(makeClient())
  const reasonOnly = content({
    reason: '只补充调整理由，不改教学安排。',
  })
  assert.equal(curriculum.composeCurriculumRevised(reasonOnly), '')
  const handWritten = content({
    preparation_original: '活动准备\n卡纸、积木',
    preparation_status: 'adjusted',
    preparation_adjustment: '活动准备\n加上定位线和记录卡',
    lesson_revised: '教师独立手写的完整二次稿',
  })
  const preserved = curriculum.applyCurriculumRevisedDraft(handWritten)
  assert.equal(preserved.lesson_revised, '教师独立手写的完整二次稿')
  const first = curriculum.applyCurriculumRevisedDraft(
    content({ process_adjustment: '两轮试搭用同一距离。' }),
  )
  const replay = curriculum.applyCurriculumRevisedDraft(
    content({ process_adjustment: '两轮试搭用同一距离。' }),
    first,
  )
  assert.equal(curriculum.curriculumContentEquals(first, replay), true)
  const edited = {
    ...first,
    process_adjustment: '两轮试搭用同一张定位卡。',
  }
  const refreshed = curriculum.applyCurriculumRevisedDraft(edited, first)
  assert.match(refreshed.lesson_revised, /同一张定位卡/)
  const handEdited = {
    ...refreshed,
    lesson_revised: '教师刚改过的二次稿',
  }
  const later = curriculum.applyCurriculumRevisedDraft(handEdited, refreshed)
  assert.equal(later.lesson_revised, '教师刚改过的二次稿')
  ok('reason-only edits do not fabricate text and derived drafts replay exactly')
}


{
  const editorSource = fs.readFileSync(
    path.join(d1Dir, 'views', 'CurriculumEditorView.vue'),
    'utf8',
  )
  assert.match(editorSource, /applyCurriculumRevisedDraft\(after, before, document\.value\)/)
  ok('column draft application composes the revision into the same save payload')
}

// 2026-11-22 repair: the auxiliary 任务 panel lists this record's AI tasks and
// saved versions read-only; a context switch clears them so another record's
// rows can never appear.
{
  const { client } = makeClient()
  const savedContent = content({
    activity_name: '已保存活动',
    activity_form: 'collective',
    goals_original: '目标原稿',
    goals_status: 'adjusted',
    reason: '历史理由',
    lesson_original: '历史原稿正文',
  })
  const versionContent = content({
    activity_name: '第一版活动',
    activity_form: 'other',
    activity_form_other: '亲子',
    goals_original: '第一版目标',
    goals_status: 'unchanged',
    lesson_original: '第一版原稿',
  })
  client.getHandler = async (url) => {
    if (url === '/api/local/curriculum-deliberations/rec-1') {
      return {
        id: 'rec-1',
        version: 3,
        content: clone(savedContent),
        document: null,
        updated_at: '2026-11-02T10:00:00',
      }
    }
    if (url.startsWith('/api/local/curriculum-deliberations/rec-1/ai/tasks?')) {
      return {
        items: [
          {
            task_id: 'ct-1',
            task_type: 'curriculum_review',
            status: 'succeeded',
            created_at: '2026-11-01T09:00:00',
          },
          {
            task_id: 'ct-2',
            task_type: 'curriculum_split',
            status: 'failed',
            created_at: '2026-11-02T09:00:00',
          },
        ],
        next_cursor: null,
      }
    }
    if (url.endsWith('/ai/tasks/ct-1/progress')) {
      return {
        available: true,
        task_id: 'ct-1',
        execution_id: 'exec-ct-1',
        attempt_id: 'attempt-ct-1',
        attempt_no: 1,
        seq: 4,
        phase: 'completed',
        elapsed_ms: 1200,
        last_data_age_ms: null,
        reasoning: '实际返回的历史思考过程',
        content_chars: 0,
        truncated: true,
      }
    }
    if (url.endsWith('/ai/tasks/ct-2/progress')) {
      return {
        available: false,
        task_id: 'ct-2',
        execution_id: 'exec-ct-2',
        attempt_id: null,
        attempt_no: 1,
        seq: 0,
        phase: 'unavailable',
        elapsed_ms: 0,
        last_data_age_ms: null,
        reasoning: '',
        content_chars: 0,
        truncated: false,
      }
    }
    if (url === '/api/local/curriculum-deliberations/rec-1/versions') {
      return {
        items: [
          { version: 3, saved_at: '2026-11-02T10:00:00' },
          { version: 2, saved_at: '2026-11-01T10:00:00' },
        ],
      }
    }
    if (url === '/api/local/curriculum-deliberations/rec-1/versions/2') {
      return {
        version: 2,
        saved_at: '2026-11-01T10:00:00',
        content: clone(versionContent),
        // Canonical retained document (curriculum_ai._build_document) as in
        // the confirmed teacher workflow: the structured blocks carry their
        // own saved paragraphs, distinct from the flat form fields.
        document: {
          schema_version: 1,
          kind: 'review',
          record_id: 'rec-1',
          base_version: 2,
          source_hash: 'a'.repeat(64),
          original: {
            blocks: [
              {
                id: 'ob-1',
                source_id: '',
                quote: '',
                section: 'goals',
                kind: 'heading',
                text: '历史原稿结构：分组比较影子。',
              },
              {
                id: 'ob-2',
                source_id: '',
                quote: '',
                section: 'goals',
                kind: 'body',
                text: '幼儿两人一组，用手电筒比较影子的大小。',
              },
            ],
          },
          revised: {
            blocks: [
              {
                id: 'rb-1',
                source_id: 'ob-1',
                quote: '历史原稿结构：分组比较影子。',
                section: 'goals',
                kind: 'heading',
                text: '历史二次稿结构：加入小组讲述。',
              },
            ],
          },
          columns: {
            goals: { original_ids: ['ob-1', 'ob-2'], revised_ids: ['rb-1'] },
            preparation: { original_ids: [], revised_ids: [] },
            process: { original_ids: [], revised_ids: [] },
            other: { original_ids: [], revised_ids: [] },
          },
        },
      }
    }
    throw new Error(`unexpected GET ${url}`)
  }
  const curriculum = loadCurriculum(client)
  const h = await mountEditor({ curriculum, client })
  const state = h.state
  assert.equal(state.loaded.value, true)
  // Opening the panel refetches the record-scoped lists.
  state.tasksOpen.value = true
  state.refreshTasksPanel()
  await wait(20)
  assert.equal(state.tasksLoading.value, false)
  assert.equal(state.tasksError.value, '')
  assert.equal(state.taskRows.value.length, 2)
  assert.equal(state.taskRows.value[0].key, 'ct-1')
  assert.equal(state.taskRows.value[0].typeLabel, '类型:curriculum_review')
  assert.equal(state.taskRows.value[0].statusLabel, '状态:succeeded')
  assert.equal(
    state.taskRows.value[0].reasoning,
    '实际返回的历史思考过程',
  )
  assert.equal(state.taskRows.value[0].reasoningTruncated, true)
  assert.equal(state.taskRows.value[1].reasoning, undefined)
  assert.equal(state.taskRows.value[1].reasoningUnavailable, true)
  assert.equal(state.versionsLoading.value, false)
  assert.equal(state.versionsError.value, '')
  assert.equal(state.versionRows.value.length, 2)
  assert.equal(state.versionRows.value[0].version, 3)
  // Selecting a version shows the full saved content read-only.
  await state.selectRecordVersion(2)
  await wait(20)
  assert.equal(state.versionDetailError.value, '')
  assert.equal(state.versionDetailLoading.value, false)
  assert.equal(state.versionDetail.value.version, 2)
  assert.equal(state.versionDetail.value.content.activity_name, '第一版活动')
  // The contract also retains the deliberation-linked document per version,
  // and its saved structure blocks are visible as teacher-legible text —
  // the r3 confirmed omission (distinct block paragraphs beyond the flat
  // form) must stay rendered.
  assert.ok(state.versionDetail.value.document)
  const documentView = state.curriculumVersionDocument.value
  assert.ok(documentView, 'the retained structured document renders rows')
  assert.equal(documentView.original.length, 2)
  assert.equal(documentView.original[0].text, '历史原稿结构：分组比较影子。')
  assert.equal(documentView.original[0].kind, 'heading')
  assert.equal(documentView.original[0].sectionLabel, '活动目标')
  assert.equal(documentView.original[0].showSectionLabel, true)
  assert.equal(documentView.original[1].text, '幼儿两人一组，用手电筒比较影子的大小。')
  assert.equal(documentView.original[1].kind, 'body')
  assert.equal(documentView.original[1].showSectionLabel, false)
  assert.equal(documentView.original[1].quote, '')
  assert.equal(documentView.revised.length, 1)
  assert.equal(documentView.revised[0].text, '历史二次稿结构：加入小组讲述。')
  assert.equal(
    documentView.revised[0].quote,
    '历史原稿结构：分组比较影子。',
    'the revised block keeps its source quote',
  )
  // Technical document fields never surface in the rendered rows.
  assert.equal(JSON.stringify(documentView).includes('source_hash'), false)
  assert.equal(JSON.stringify(documentView).includes('base_version'), false)
  assert.equal(
    state.curriculumVersionRowText(state.versionDetail.value.content, {
      label: '目标修订状态',
      key: 'goals_status',
    }),
    '保持原设计不变',
  )
  assert.equal(
    state.curriculumVersionRowText(state.versionDetail.value.content, {
      label: '活动形式',
      key: 'activity_form',
    }),
    '其他：亲子',
  )
  assert.equal(
    state.curriculumVersionRowText(state.versionDetail.value.content, {
      label: '目标原稿',
      key: 'goals_original',
    }),
    '第一版目标',
  )
  assert.equal(
    state.curriculumVersionRowText(state.versionDetail.value.content, {
      label: '未填字段',
      key: 'reason',
    }),
    '（空）',
  )
  // The panel never writes: a profile/context switch clears all rows.
  state.resetForContext()
  await wait(20)
  assert.equal(state.taskRows.value.length, 0)
  assert.equal(state.versionRows.value.length, 0)
  assert.equal(state.versionDetail.value, null)
  assert.equal(state.selectedVersion.value, null)
  ok('curriculum tasks panel lists AI tasks, opens saved versions read-only and resets with context')
}

// r2 regression: two version clicks whose responses finish reversed, plus a
// refresh while a read is in flight — a slow stale response must never
// overwrite the newest selection's detail, spinner or error.
{
  const { client } = makeClient()
  const pending = new Map()
  const savedContent = content({ activity_name: '已保存活动' })
  client.getHandler = async (url) => {
    if (url === '/api/local/curriculum-deliberations/rec-1') {
      return {
        id: 'rec-1',
        version: 3,
        content: clone(savedContent),
        document: null,
        updated_at: '2026-11-02T10:00:00',
      }
    }
    if (url.startsWith('/api/local/curriculum-deliberations/rec-1/ai/tasks?')) {
      return { items: [], next_cursor: null }
    }
    if (url === '/api/local/curriculum-deliberations/rec-1/versions') {
      return {
        items: [
          { version: 3, saved_at: '2026-11-03T10:00:00' },
          { version: 2, saved_at: '2026-11-02T10:00:00' },
        ],
      }
    }
    const match = /^\/api\/local\/curriculum-deliberations\/rec-1\/versions\/(\d+)$/.exec(url)
    if (match) {
      const version = Number(match[1])
      return new Promise((resolve, reject) => {
        pending.set(version, {
          resolve: () =>
            resolve({
              version,
              saved_at: `2026-11-0${version}T10:00:00`,
              content: content({ activity_name: `第${version}版活动` }),
              document: null,
            }),
          reject: () => reject(new Error('network reset')),
        })
      })
    }
    throw new Error(`unexpected GET ${url}`)
  }
  const curriculum = loadCurriculum(client)
  const h = await mountEditor({ curriculum, client })
  const state = h.state
  state.tasksOpen.value = true
  state.refreshTasksPanel()
  await wait(20)
  assert.equal(state.versionRows.value.length, 2)
  // Click v2, then v3 while v2 is still pending: both share one generation,
  // only the newest request may write.
  state.selectRecordVersion(2)
  await wait(10)
  assert.equal(state.selectedVersion.value, 2)
  assert.equal(state.versionDetailLoading.value, true)
  state.selectRecordVersion(3)
  await wait(10)
  assert.equal(state.selectedVersion.value, 3)
  assert.equal(state.versionDetailLoading.value, true)
  pending.get(3).resolve()
  await wait(20)
  assert.equal(state.versionDetail.value.version, 3)
  assert.equal(state.versionDetail.value.content.activity_name, '第3版活动')
  assert.equal(state.versionDetailLoading.value, false)
  assert.equal(state.versionDetailError.value, '')
  // The slow v2 response finishes last and must not overwrite anything.
  pending.get(2).resolve()
  await wait(20)
  assert.equal(state.versionDetail.value.version, 3)
  assert.equal(state.versionDetail.value.content.activity_name, '第3版活动')
  assert.equal(state.selectedVersion.value, 3)
  assert.equal(state.versionDetailLoading.value, false)
  assert.equal(state.versionDetailError.value, '')
  // Refresh while a read is in flight: the pending read is retired, the
  // spinner clears with the refresh, and its late rejection never surfaces
  // an error.
  state.selectRecordVersion(2)
  await wait(10)
  assert.equal(state.versionDetailLoading.value, true)
  state.refreshTasksPanel()
  await wait(20)
  assert.equal(state.selectedVersion.value, null)
  assert.equal(state.versionDetail.value, null)
  assert.equal(state.versionDetailLoading.value, false)
  pending.get(2).reject()
  await wait(20)
  assert.equal(state.versionDetail.value, null)
  assert.equal(state.versionDetailError.value, '')
  assert.equal(state.versionDetailLoading.value, false)
  ok('slow stale curriculum version responses never overwrite the newest selection or a refresh')
}

// r3: the retained structured document projects teacher-legible rows from the
// canonical _build_document schema, tolerates older/optional shapes, and
// never surfaces technical fields.
{
  const { client } = makeClient()
  const curriculum = loadCurriculum(client)
  const view = curriculum.curriculumDocumentView
  assert.equal(typeof view, 'function')

  // Older compatible shape: one top-level blocks list renders as the
  // original column with safe defaults for missing optional fields.
  const legacy = view({
    blocks: [
      { id: 'b1', section: 'process', text: '旧版单列结构：先观察再记录。' },
      { id: 'b2', section: 'other', text: '安全提示：注意用电。', kind: 'heading' },
    ],
  })
  assert.ok(legacy)
  assert.equal(legacy.original.length, 2)
  assert.equal(legacy.revised.length, 0)
  assert.equal(legacy.original[0].text, '旧版单列结构：先观察再记录。')
  assert.equal(legacy.original[0].kind, 'body', 'absent kind falls back to body')
  assert.equal(legacy.original[0].quote, '', 'absent quote stays empty')
  assert.equal(legacy.original[0].sectionLabel, '活动过程')
  assert.equal(legacy.original[1].sectionLabel, '其他内容')
  assert.equal(legacy.original[1].showSectionLabel, true, 'section transitions relabel')
  assert.equal(legacy.original[1].kind, 'heading')

  // Section labels repeat at every transition and order is preserved.
  const ordered = view({
    original: {
      blocks: [
        { id: 'g1', section: 'goals', kind: 'heading', text: '目标段' },
        { id: 'g2', section: 'goals', kind: 'body', text: '目标正文' },
        { id: 'p1', section: 'preparation', kind: 'heading', text: '准备段' },
      ],
    },
    revised: { blocks: [] },
  })
  assert.equal(ordered.original.map((row) => row.showSectionLabel).join(','), 'true,false,true')
  assert.equal(ordered.original[2].sectionLabel, '活动准备')

  // Unknown/absent sections and nothing-legible documents stay safe.
  assert.equal(view(null), null)
  assert.equal(view(undefined), null)
  assert.equal(view({ original: { blocks: [] }, revised: { blocks: [] } }), null)
  const partial = view({
    original: {
      blocks: [
        { id: 'x1', section: 'unknown-section', text: '未知栏目仍可读。' },
        { id: 'x2', section: 'goals' },
        'not-a-block',
      ],
    },
  })
  assert.ok(partial)
  assert.equal(partial.original.length, 1)
  // An unrecognized older section label falls back to a Chinese label, so a
  // teacher never sees a technical key.
  assert.equal(partial.original[0].sectionLabel, '其他内容')
  assert.equal(partial.original[0].text, '未知栏目仍可读。')

  // Technical fields never reach the rendered rows.
  const projected = view({
    schema_version: 2,
    kind: 'split',
    record_id: 'rec-9',
    base_version: 7,
    source_hash: 'f'.repeat(64),
    original: { blocks: [{ id: 't1', source_id: 's1', section: 'goals', kind: 'body', text: '正文', quote: '引文' }] },
    revised: { blocks: [] },
    columns: { goals: { original_ids: ['t1'], revised_ids: [] } },
  })
  const flat = JSON.stringify(projected)
  assert.equal(flat.includes('source_hash'), false)
  assert.equal(flat.includes('base_version'), false)
  assert.equal(flat.includes('record_id'), false)
  assert.equal(flat.includes('columns'), false)
  assert.equal(flat.includes('source_id'), false)
  assert.ok(flat.includes('引文'), 'teacher quotes are kept')
  ok('retained curriculum document renders teacher blocks from canonical and legacy shapes')
}
console.log(`curriculum: ${passed} checks passed`)
