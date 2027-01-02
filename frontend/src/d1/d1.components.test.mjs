/**
 * D1 component-level async regressions (review §9 R1–R6).
 *
 * These tests execute the *actual SFC script setups* — App.vue close/settings
 * routes, the real editor save path, the settings preview/apply flow and the
 * export dialog lifecycle — in memory with real Vue refs/watchers and a
 * controlled host bridge / API layer. They are not DOM or real-WebView2
 * operations; the real window checks stay separate.
 *
 * Run with:  node src/d1/d1.components.test.mjs
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import vm from 'node:vm'
import { fileURLToPath } from 'node:url'
import { compileScript, parse } from '@vue/compiler-sfc'
import ts from 'typescript'
import * as vue from 'vue'
import zhCn from 'element-plus/es/locale/lang/zh-cn'

const d1Dir = path.dirname(fileURLToPath(import.meta.url))
const frontendDir = path.resolve(d1Dir, '..', '..')

let passed = 0
function ok(name) {
  passed += 1
  console.log(`  ok - ${name}`)
}

function deferred() {
  let resolve, reject
  const promise = new Promise((yes, no) => {
    resolve = yes
    reject = no
  })
  return { promise, resolve, reject }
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
  constructor({ overrides = {}, fetchImpl, document } = {}) {
    this.overrides = overrides
    this.fetchImpl = fetchImpl ?? (() => Promise.reject(new Error('no fetch')))
    this.document = document
    this.messages = []
    this.mounted = []
    this.unmounts = []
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
      document: harness.document,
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

  /** Compile one real SFC and return its component definition. */
  loadSfc(relativePath) {
    const file = path.join(d1Dir, relativePath)
    const source = fs.readFileSync(file, 'utf8')
    const { descriptor } = parse(source, { filename: file })
    const compiled = compileScript(descriptor, { id: relativePath }).content
    return this._evaluate(compiled, file).default
  }

  /** Run the real component setup with controlled props/emit. */
  setup(relativePath, props = {}) {
    const component = this.loadSfc(relativePath)
    const emitted = []
    const reactiveProps = vue.reactive(props)
    const state = component.setup(reactiveProps, {
      expose() {},
      emit: (...args) => emitted.push(args),
    })
    return { state, emitted, props: reactiveProps }
  }

  runMounted() {
    for (const hook of this.mounted) hook()
  }

  unmount() {
    for (const hook of this.unmounts) hook()
  }
}

// ---------------------------------------------------------------------------
// Fixtures
// ---------------------------------------------------------------------------

function contextFixture(overrides = {}) {
  return {
    status: 'ready',
    profile: { id: 'u1', display_name: '王老师' },
    school_name: '示范幼儿园',
    class: { id: 'c1', name: '中一班', grade: 'middle' },
    term: {
      id: 't1',
      name: '2026 年秋季学期',
      start_date: '2026-09-01',
      end_date: '2026-09-30',
    },
    calendar_revision: { id: 'r1', revision_no: 1 },
    config_version: 1,
    as_of_date: '2026-09-15',
    terms: [
      {
        id: 't1',
        name: '2026 年秋季学期',
        start_date: '2026-09-01',
        end_date: '2026-09-30',
        current_calendar_revision_id: 'r1',
      },
    ],
    ...overrides,
  }
}

function planFixture(overrides = {}) {
  return {
    id: 'p1',
    class_id: 'c1',
    term_id: 't1',
    plan_date: '2026-09-15',
    week_number: 3,
    weekday: 2,
    class_name: '中一班',
    grade: 'middle',
    school_name: '示范幼儿园',
    current_content_version: 1,
    updated_at: '2026-09-15T08:00:00Z',
    content: {
      id: 'cc1',
      version: 1,
      raw_lesson_plan: null,
      split_baseline: null,
      adopted_content: {},
      editor_id: 'u1',
      created_at: '2026-09-15T08:00:00Z',
    },
    ...overrides,
  }
}

class ApiError extends Error {
  constructor(status, message, code, details) {
    super(message)
    this.status = status
    this.code = code
    this.details = details
  }
}

function hostApi({ completeClose, closeState, saveDocx, saveResult } = {}) {
  const calls = []
  /**
   * Minimal host model for the close protocol: like the real
   * ``CloseCoordinator``, only the *current* request id answers with its real
   * state; every other id is ``unknown`` (R1 §14.3). Every request also
   * carries a monotonically increasing host generation (R1 §15.3): every
   * answer produced while an id is current carries that request's generation,
   * so a late answer produced before a newer request began can be told apart
   * from a fresh one. Tests begin a request with
   * ``host.closeHost.begin(id)`` before delivering its notification.
   */
  let generationSeq = 0
  let pageBusy = false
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
    end(id, state = 'canceled') {
      if (this.currentId === id && this.state === 'pending') {
        this.state = state
      }
      return this
    },
  }
  return {
    calls,
    closeHost,
    setPageBusy(value) {
      pageBusy = value === true
    },
    pageBusy: () => pageBusy,
    api: {
      get_bootstrap: async () => ({
        bridge_protocol: 1,
        launch_token: 'T',
        page_ticket: 'ticket-test',
      }),
      page_ready: async () => ({ accepted: true }),
      set_page_busy: async (payload) => {
        calls.push({ name: 'set_page_busy', payload })
        if (payload.page_ticket !== 'ticket-test') {
          return { accepted: false, busy: pageBusy, seq: 0 }
        }
        pageBusy = payload.busy === true
        return { accepted: true, busy: pageBusy, seq: payload.seq }
      },
      complete_close: async (payload) => {
        calls.push({ name: 'complete_close', payload })
        if (completeClose) return completeClose(payload)
        const id = payload.close_request_id
        if (id !== closeHost.currentId) {
          return {
            accepted: false,
            state: closeHost.state === 'idle' ? 'unknown' : closeHost.state,
          }
        }
        if (closeHost.state !== 'pending') {
          return { accepted: false, state: closeHost.state }
        }
        if (payload.allow && pageBusy) {
          closeHost.state = 'canceled'
          return { accepted: false, state: 'canceled' }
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
      save_docx: async (payload) => {
        calls.push({ name: 'save_docx', payload })
        if (!saveDocx) return { status: 'saved', filename: 'x.docx', bytes: 3 }
        return saveDocx(payload)
      },
      get_save_result: async (payload) => {
        calls.push({ name: 'get_save_result', payload })
        if (!saveResult) return { status: 'unknown' }
        return saveResult(payload)
      },
    },
  }
}

async function settle(times = 3) {
  for (let i = 0; i < times; i += 1) await Promise.resolve()
  // Let every pending microtask (including the close-authority confirmation
  // round trips) flush; real timer-based waits (300ms save polls, 500ms
  // query retries) are not advanced by a 0ms tick.
  await new Promise((resolve) => setTimeout(resolve, 0))
  await vue.nextTick()
}

async function waitUntil(condition, what = 'condition') {
  for (let i = 0; i < 400; i += 1) {
    if (condition()) return
    await new Promise((resolve) => setTimeout(resolve, 1))
  }
  throw new Error(`timed out waiting for ${what}`)
}

// ---------------------------------------------------------------------------
// App.vue: close protocol (R1) and settings route (R5)
// ---------------------------------------------------------------------------

async function mountApp({ hostCalls, editor, fetchImpl, document } = {}) {
  const host = hostCalls ?? hostApi()
  const harness = new Harness({
    document,
    overrides: {
      './client': {
        apiGet: async (path) => {
          // D2 W5: the close-time live-task probe reads the task list; the D1
          // fixture models an empty list (no live AI tasks).
          if (
            String(path).startsWith('/api/local/ai/tasks') ||
            String(path).startsWith('/api/local/ai/observation-tasks')
          ) {
            return { items: [], next_cursor: null }
          }
          return contextFixture()
        },
        apiPost: async () => {
          throw new Error('unexpected apiPost')
        },
        ApiError,
        setSessionToken() {},
        sessionHeaders: () => ({}),
      },
    },
  })
  harness.window.pywebview = { api: host.api }
  if (fetchImpl) harness.fetchImpl = fetchImpl
  const { state, emitted } = harness.setup('App.vue', {})
  if (editor) state.registerEditor(editor)
  return { harness, host, state, emitted }
}

async function testRestrictedReleaseHidesPausedModulesAndNavigation() {
  const stable = hostApi()
  stable.api.get_bootstrap = async () => ({
    bridge_protocol: 1,
    launch_token: 'T',
    release_profile: 'stable-plans',
    allowed_modules: [
      'workbench', 'todos', 'daily', 'weekly', 'collaboration', 'settings',
    ],
  })
  const app = await mountApp({ hostCalls: stable })
  app.harness.runMounted()
  await waitUntil(() => app.state.bootState.value === 'ready', 'stable boot')
  assert.equal(app.state.moduleEnabled('daily'), true)
  assert.equal(app.state.moduleEnabled('weekly'), true)
  assert.equal(app.state.moduleEnabled('settings'), true)
  assert.equal(app.state.moduleEnabled('observations'), false)
  assert.equal(app.state.moduleEnabled('listening'), false)
  assert.equal(app.state.moduleEnabled('curriculum'), false)

  const moduleBefore = app.state.activeModule.value
  await app.state.goModule('observations')
  await app.state.goModule('listening')
  await app.state.goModule('curriculum')
  app.state.openObservationsFromWorkbench()
  await app.state.openListeningFromWorkbench()
  app.state.openCurriculumFromWorkbench()
  assert.equal(app.state.activeModule.value, moduleBefore)
  assert.notEqual(app.state.view.value.name, 'observations')
  assert.notEqual(app.state.view.value.name, 'listening-records')
  assert.notEqual(app.state.view.value.name, 'curriculum-plans')
  assert.ok(app.harness.messages.includes('该模块未在当前版本开放'))

  const full = hostApi()
  full.api.get_bootstrap = async () => ({
    bridge_protocol: 1,
    launch_token: 'T',
    release_profile: 'full',
    allowed_modules: [
      'workbench', 'todos', 'daily', 'weekly', 'observations', 'listening',
      'curriculum', 'collaboration', 'settings',
    ],
  })
  const preview = await mountApp({ hostCalls: full })
  preview.harness.runMounted()
  await waitUntil(() => preview.state.bootState.value === 'ready', 'full boot')
  assert.equal(preview.state.moduleEnabled('observations'), true)
  assert.equal(preview.state.moduleEnabled('listening'), true)
  assert.equal(preview.state.moduleEnabled('curriculum'), true)
  const appSource = fs.readFileSync(path.join(d1Dir, 'App.vue'), 'utf8')
  for (const module of ['observations', 'listening', 'curriculum']) {
    assert.ok(
      appSource.includes(`v-if="moduleEnabled('${module}')"`),
      `missing nav gate for ${module}`,
    )
  }
  ok('stable release hides and blocks observation/listening/curriculum; preview keeps all five')
}

async function testSettingsCollapsesMainModuleNavigation() {
  const app = await mountApp({})
  app.harness.runMounted()
  await waitUntil(() => app.state.bootState.value === 'ready', 'boot')
  assert.equal(app.state.moduleNavExpanded.value, true)
  await app.state.goSettings()
  await settle()
  assert.equal(
    app.state.moduleNavExpanded.value,
    false,
    'entering Settings collapses the main module rail',
  )
  await app.state.goModule('workbench')
  await settle()
  assert.equal(
    app.state.moduleNavExpanded.value,
    true,
    'returning to the workbench home restores the module rail',
  )
  ok('settings: entering the page collapses the main module navigation')
}

async function testCloseFailedPageBarrierDeniesImmediately() {
  const host = hostApi()
  const app = await mountApp({ hostCalls: host })
  app.harness.runMounted()
  await waitUntil(() => app.state.bootState.value === 'ready', 'boot')
  host.api.set_page_busy = async () => ({ accepted: false, busy: true, seq: 0 })
  app.state.installRequested.value = true
  host.closeHost.begin('c1')
  await app.state.onRequestClose('c1')
  const completes = host.calls.filter((call) => call.name === 'complete_close')
  assert.deepEqual(
    completes.map((call) => call.payload.allow),
    [false],
    'the uncertain barrier is denied through the existing handshake',
  )
  assert.equal(app.state.closeLocked.value, false)
  assert.equal(app.state.installRequested.value, false)
  assert.match(app.state.installError.value, /关闭未完成/)
  ok('close: a failed idle-barrier flush denies immediately and clears install intent')
}

async function testCloseFailedPageBarrierNeverTouchesCanceledRequest() {
  const host = hostApi()
  const app = await mountApp({ hostCalls: host })
  app.harness.runMounted()
  await waitUntil(() => app.state.bootState.value === 'ready', 'boot')
  const barrier = deferred()
  host.api.set_page_busy = async (payload) => {
    host.calls.push({ name: 'set_page_busy', payload })
    return barrier.promise
  }
  host.closeHost.begin('c1')
  const closing = app.state.onRequestClose('c1')
  await waitUntil(
    () => host.calls.some((call) => call.name === 'set_page_busy' && call.payload.busy === false),
    'close barrier flush',
  )
  app.state.onCloseAborted('c1', 'timeout')
  barrier.resolve({ accepted: false, busy: true, seq: 0 })
  await closing
  assert.equal(
    host.calls.filter((call) => call.name === 'complete_close').length,
    0,
    'an aborted request sends no allow or deny after its late flush result',
  )
  assert.equal(app.state.closeLocked.value, false)
  ok('close: a canceled request stays untouched after a late barrier failure')
}

async function testCloseFreezesBeforeAllowAndKeepsFinalClosing() {
  const host = hostApi({
    completeClose: (payload) => ({ accepted: true, state: 'closing' }),
  })
  // Record the freeze state at the moment the allow leaves the page.
  const allowStates = []
  const original = host.api.complete_close
  host.api.complete_close = async (payload) => {
    allowStates.push({ allow: payload.allow, locked: app.state.closeLocked.value })
    return original(payload)
  }
  const app = await mountApp({ hostCalls: host })
  host.closeHost.begin('c1')
  await app.state.onRequestClose('c1')
  assert.deepEqual(allowStates, [{ allow: true, locked: true }])
  assert.equal(app.state.closeLocked.value, true)
  assert.equal(app.state.closeFinalAllowed.value, true)
  // A late aborted notification must never override the final closing.
  app.state.onCloseAborted('c1', 'timeout')
  assert.equal(app.state.closeLocked.value, true)
  assert.equal(app.state.activeCloseId.value, 'c1')
  // A duplicate/late request is ignored while the final closing stands.
  const callsBefore = host.calls.length
  await app.state.onRequestClose('c2')
  assert.equal(host.calls.length, callsBefore)
  ok('close: freeze precedes the allow; late aborted/duplicate never override closing')
}

async function testCloseFlushesStalePageBarrierBeforeAllow() {
  const host = hostApi()
  const app = await mountApp({ hostCalls: host })
  app.harness.runMounted()
  await waitUntil(() => app.state.bootState.value === 'ready', 'boot')
  // The host still holds an older "busy" barrier from a finished write.
  host.setPageBusy(true)
  host.closeHost.begin('c1')
  await app.state.onRequestClose('c1')
  const flushIndex = host.calls.findIndex(
    (call) => call.name === 'set_page_busy' && call.payload.busy === false,
  )
  const allowIndex = host.calls.findIndex(
    (call) => call.name === 'complete_close' && call.payload.allow === true,
  )
  assert.ok(flushIndex >= 0, 'the idle barrier is sent before the allow')
  assert.ok(allowIndex > flushIndex, 'the host observes idle before complete_close')
  assert.equal(app.state.closeFinalAllowed.value, true)
  assert.ok(
    !app.harness.messages.some((message) => String(message).includes('关闭已取消')),
    'a stale barrier never produces the misleading cancel notice',
  )
  ok('close: the idle page barrier is flushed before the final allow')
}

async function testCloseUnconfirmedKeepsFreezeAndId() {
  let authorityQueries = 0
  const host = hostApi({
    completeClose: () => {
      throw new Error('bridge lost')
    },
    closeState: () => {
      authorityQueries += 1
      // The two authority confirmation queries succeed (same host
      // generation); the reply-recovery queries afterwards fail, so the
      // outcome stays unconfirmed.
      if (authorityQueries <= 2) return { state: 'pending', generation: 7 }
      throw new Error('query lost')
    },
  })
  const app = await mountApp({ hostCalls: host })
  host.closeHost.begin('c9')
  const started = Date.now()
  await app.state.onRequestClose('c9')
  assert.ok(Date.now() - started >= 1000, 'bounded query attempts were awaited')
  assert.equal(app.state.closeLocked.value, true, 'communication failure keeps the freeze')
  assert.equal(app.state.activeCloseId.value, 'c9')
  // No implicit deny was sent (the request id may still be pending host-side).
  const deny = host.calls.filter(
    (call) => call.name === 'complete_close' && call.payload.allow === false,
  )
  assert.equal(deny.length, 0)
  // The host's explicit cancel notification resolves the freeze.
  app.state.onCloseAborted('c9', 'timeout')
  assert.equal(app.state.closeLocked.value, false)
  assert.equal(app.state.activeCloseId.value, null)
  ok('close: lost reply + failed queries keep freeze/id; explicit abort unlocks')
}

async function testClosePendingKeepsFreezeUntilAbort() {
  const host = hostApi({
    completeClose: () => ({ accepted: true, state: 'pending' }),
    closeState: () => ({ state: 'pending', generation: 5 }),
  })
  const app = await mountApp({ hostCalls: host })
  host.closeHost.begin('c3')
  await app.state.onRequestClose('c3')
  assert.equal(app.state.closeLocked.value, true)
  assert.equal(app.state.activeCloseId.value, 'c3')
  app.state.onCloseAborted('c3', 'timeout')
  assert.equal(app.state.closeLocked.value, false)
  ok('close: pending keeps the freeze and the id until an explicit terminal answer')
}

async function testCloseExplicitCanceledAndUnknownUnlock() {
  for (const [stateName, payload] of [
    ['canceled', { accepted: false, state: 'canceled' }],
    ['unknown', { accepted: false, state: 'unknown' }],
  ]) {
    const host = hostApi({ completeClose: () => payload })
    host.closeHost.begin(`c-${stateName}`)
    const app = await mountApp({ hostCalls: host })
    await app.state.onRequestClose(`c-${stateName}`)
    assert.equal(app.state.closeLocked.value, false, stateName)
    assert.equal(app.state.closeFinalAllowed.value, false, stateName)
    assert.equal(app.state.activeCloseId.value, null, stateName)
  }
  ok('close: explicit canceled/unknown stay on the page and unlock')
}

async function testCloseWithDirtyEditorSavesFirst() {
  const order = []
  let dirty = true
  const editor = {
    isDirty: () => dirty,
    identity: () => 'p1:0',
    saveCurrent: async () => {
      order.push('save')
      dirty = false
      return 'saved'
    },
  }
  const host = hostApi({
    completeClose: () => {
      order.push('allow')
      return { accepted: true, state: 'closing' }
    },
  })
  const app = await mountApp({ hostCalls: host, editor })
  host.closeHost.begin('c4')
  await app.state.onRequestClose('c4')
  assert.deepEqual(order, ['save', 'allow'])
  assert.equal(app.state.closeLocked.value, true)
  ok('close: dirty editor saves before the allow is sent')
}

async function testCloseSaveFailureDeniesPendingRequest() {
  const editor = {
    isDirty: () => true,
    identity: () => 'p1:0',
    saveCurrent: async () => 'failed',
  }
  const host = hostApi()
  const app = await mountApp({ hostCalls: host, editor })
  host.closeHost.begin('c5')
  await app.state.onRequestClose('c5')
  const complete = host.calls.filter((call) => call.name === 'complete_close')
  assert.equal(complete.length, 1)
  assert.equal(complete[0].payload.allow, false)
  assert.equal(complete[0].payload.close_request_id, 'c5')
  assert.equal(app.state.closeLocked.value, false)
  ok('close: a failed save denies the pending close and stays interactive')
}

async function testSettingsDraftBlocksClose() {
  const host = hostApi()
  const app = await mountApp({ hostCalls: host })
  app.state.view.value = { name: 'settings' }
  app.state.settingsDraftActive.value = true
  host.closeHost.begin('c6')
  await app.state.onRequestClose('c6')
  const complete = host.calls.filter((call) => call.name === 'complete_close')
  assert.equal(complete.length, 1)
  assert.equal(complete[0].payload.allow, false)
  assert.equal(app.state.closeLocked.value, false)
  ok('close: an unconfirmed settings draft keeps the window (allow=false)')
}

async function testSettingsBackNavigatesToWorkbench() {
  const app = await mountApp({})
  app.state.view.value = { name: 'settings' }
  let ran = false
  app.state.onSettingsLeave(() => {
    ran = true
    return 'left'
  })
  await settle()
  assert.equal(ran, true)
  assert.equal(app.state.view.value.name, 'workbench')
  ok('settings: back to workbench navigates (R5)')

  // The draft guard stays in force: an unconfirmed draft blocks leaving.
  app.state.view.value = { name: 'settings' }
  app.state.settingsDraftActive.value = true
  let ranBlocked = false
  app.state.onSettingsLeave(() => {
    ranBlocked = true
    return 'left'
  })
  await settle()
  assert.equal(ranBlocked, false)
  assert.equal(app.state.view.value.name, 'settings')
  ok('settings: unconfirmed draft still blocks leaving')
}

// ---------------------------------------------------------------------------
// App.vue / views: the close-specific freeze covers every page (R1)
// ---------------------------------------------------------------------------

async function testCloseLateReplyAfterCancelNotificationNeverRevives() {
  const host = hostApi()
  const app = await mountApp({ hostCalls: host })
  let firstCall = true
  const originalComplete = host.api.complete_close
  host.api.complete_close = async (payload) => {
    if (firstCall && payload.close_request_id === 'A') {
      firstCall = false
      host.calls.push({ name: 'complete_close', payload })
      // The host canceled A (a native save started) and notified the page
      // before the reply was delivered; the reply still claims closing.
      app.state.onCloseAborted('A', 'save_in_flight')
      return { accepted: true, state: 'closing' }
    }
    return originalComplete(payload)
  }
  host.closeHost.begin('A')
  await app.state.onRequestClose('A')
  assert.equal(
    app.state.closeFinalAllowed.value,
    false,
    'a late closing reply must never revive a canceled request',
  )
  assert.equal(app.state.closeLocked.value, false)
  assert.equal(app.state.activeCloseId.value, null)
  // The terminal A state stays terminal: nothing is sent for it afterwards.
  assert.equal(
    host.calls.filter(
      (call) => call.name === 'complete_close' && call.payload.close_request_id === 'A',
    ).length,
    1,
  )
  // A new close request is handled normally: the host really receives it.
  host.closeHost.begin('B')
  await app.state.onRequestClose('B')
  const bCalls = host.calls.filter(
    (call) => call.name === 'complete_close' && call.payload.close_request_id === 'B',
  )
  assert.equal(bCalls.length, 1)
  assert.equal(bCalls[0].payload.allow, true)
  assert.equal(app.state.closeFinalAllowed.value, true)
  assert.equal(app.state.activeCloseId.value, 'B')
  ok('close: canceled request never revived; a new request still reaches the host')
}

async function testCloseWaitsForCompositionSettleBeforeCleanAllow() {
  const host = hostApi({
    completeClose: () => ({ accepted: true, state: 'closing' }),
  })
  // One shared gate: the coordinator settles before its clean check and the
  // final check settles once more before the freeze — both must wait.
  let release
  const settleGate = new Promise((resolve) => {
    release = resolve
  })
  const editor = {
    isDirty: () => false,
    identity: () => 'p1:0',
    settle: () => settleGate,
    saveCurrent: async () => 'unchanged',
  }
  const app = await mountApp({ hostCalls: host, editor })
  host.closeHost.begin('C1')
  const pending = app.state.onRequestClose('C1')
  await settle()
  assert.equal(
    host.calls.filter((call) => call.name === 'complete_close').length,
    0,
    'no allow leaves before the composition settles',
  )
  release()
  await pending
  const completes = host.calls.filter((call) => call.name === 'complete_close')
  assert.equal(completes.length, 1)
  assert.equal(completes[0].payload.allow, true)
  assert.equal(app.state.closeFinalAllowed.value, true)
  ok('close: a pending composition settles before the final allow (R15)')
}

function closeCallsFor(host, id) {
  return host.calls.filter(
    (call) => call.name === 'complete_close' && call.payload.close_request_id === id,
  )
}

async function testCloseAbortedReleasesCoordinatorWhileReplyNeverReturns() {
  // A's complete_close reply never answers. The host authoritatively aborts
  // A; navigation and a new close must proceed while A's promise is still
  // pending (R1).
  const never = deferred()
  const host = hostApi({
    completeClose: (payload) =>
      payload.close_request_id === 'A'
        ? never.promise
        : { accepted: true, state: 'closing' },
  })
  const app = await mountApp({ hostCalls: host })
  host.closeHost.begin('A')
  const a = app.state.onRequestClose('A')
  await waitUntil(() => closeCallsFor(host, 'A').length === 1, 'A allow')
  app.state.onCloseAborted('A', 'timeout')
  await settle()
  assert.equal(app.state.coordinator.isBusy(), false, 'the wait bound to A is released')
  assert.equal(app.state.closeLocked.value, false)
  assert.equal(app.state.activeCloseId.value, null)
  assert.equal(app.state.closeFinalAllowed.value, false)

  // Navigation runs while A's bridge promise is still unanswered.
  let navRan = false
  const nav = await app.state.leaveForAction('settings', () => {
    navRan = true
    return 'left'
  })
  assert.equal(nav, 'left')
  assert.equal(navRan, true)
  assert.equal(app.state.view.value.name, 'settings')

  // A new close request reaches the host with allow=true, still with A
  // unresolved; nothing further is ever sent for A.
  host.closeHost.begin('B')
  const b = app.state.onRequestClose('B')
  await waitUntil(() => closeCallsFor(host, 'B').length === 1, 'B allow')
  assert.equal(closeCallsFor(host, 'B')[0].payload.allow, true)
  await b
  assert.equal(app.state.closeFinalAllowed.value, true)
  assert.equal(app.state.activeCloseId.value, 'B')
  assert.equal(closeCallsFor(host, 'A').length, 1, 'no late allow/deny for the aborted A')
  ok('close: an aborted request releases the coordinator; navigation and a new close proceed')
}

async function testCloseAbortedDuringSaveKeepsSaveAndNeverExecutesOldAction() {
  // The authoritative cancel arrives while the close-triggered save is still
  // in flight: the save is not discarded, the coordinator wait is released,
  // and the cancelled close never sends an allow/deny for the old id.
  const saveGate = deferred()
  let dirty = true
  const editor = {
    isDirty: () => dirty,
    identity: () => 'p1:0',
    saveCurrent: async () => {
      await saveGate.promise
      dirty = false
      return 'saved'
    },
  }
  const host = hostApi()
  const app = await mountApp({ hostCalls: host, editor })
  host.closeHost.begin('A')
  const a = app.state.onRequestClose('A')
  let aSettled = false
  void a.then(() => {
    aSettled = true
  })
  await settle()
  assert.equal(host.calls.filter((call) => call.name === 'complete_close').length, 0)
  app.state.onCloseAborted('A', 'timeout')
  await settle()
  assert.equal(app.state.coordinator.isBusy(), false, 'the wait is released during the save')
  assert.equal(app.state.closeLocked.value, false)
  assert.equal(aSettled, false, 'the in-flight save is still awaited, not discarded')

  saveGate.resolve('saved')
  await a
  assert.equal(aSettled, true)
  assert.equal(
    host.calls.filter((call) => call.name === 'complete_close').length,
    0,
    'a cancelled close never executes the old allow/deny',
  )
  assert.equal(app.state.closeFinalAllowed.value, false)
  assert.equal(app.state.activeCloseId.value, null)
  // New navigation works immediately.
  const nav = await app.state.leaveForAction('settings', () => 'left')
  assert.equal(nav, 'left')
  ok('close: an abort during the save keeps the save but never executes the old action')
}

async function testCloseLateReplyWhileNewRequestPendingNeverTouchesIt() {
  const lateA = deferred()
  const lateB = deferred()
  const host = hostApi({
    completeClose: (payload) =>
      payload.close_request_id === 'A' ? lateA.promise : lateB.promise,
  })
  const app = await mountApp({ hostCalls: host })
  host.closeHost.begin('A')
  const a = app.state.onRequestClose('A')
  await waitUntil(() => closeCallsFor(host, 'A').length === 1, 'A allow')
  app.state.onCloseAborted('A', 'timeout')
  await settle()

  // A new close B is in flight (still pending host-side).
  host.closeHost.begin('B')
  const b = app.state.onRequestClose('B')
  await waitUntil(() => closeCallsFor(host, 'B').length === 1, 'B allow')
  assert.equal(app.state.activeCloseId.value, 'B')
  assert.equal(app.state.closeLocked.value, true)
  assert.equal(app.state.closeFinalAllowed.value, false)

  // A's late closing reply arrives while B is pending: B's terminal state is
  // untouched and no extra call is sent for A.
  lateA.resolve({ accepted: true, state: 'closing' })
  await a
  await settle()
  assert.equal(app.state.activeCloseId.value, 'B')
  assert.equal(app.state.closeLocked.value, true)
  assert.equal(
    app.state.closeFinalAllowed.value,
    false,
    'a late A closing never sets the final closing for B',
  )
  assert.equal(app.state.coordinator.isBusy(), true, 'B still owns the coordinator wait')
  assert.equal(closeCallsFor(host, 'A').length, 1)
  assert.equal(closeCallsFor(host, 'B').length, 1)
  assert.equal(closeCallsFor(host, 'B')[0].payload.allow, true)

  // B completes normally for its own id.
  lateB.resolve({ accepted: true, state: 'closing' })
  await b
  assert.equal(app.state.closeFinalAllowed.value, true)
  assert.equal(app.state.activeCloseId.value, 'B')
  ok('close: a late reply for the cancelled request never touches the new pending one')
}

async function testCloseAbortedDuringNativeSaveWaitNeverRevivesOldRequest() {
  // The authoritative cancel arrives while A waits for the in-flight native
  // save (before the coordinator entry, review §12.3): once the save ends,
  // A must send no allow/deny, must not freeze, and must not occupy the
  // coordinator; navigation and a new close B proceed while A's bridge
  // promise is still unanswered.
  const never = deferred()
  const host = hostApi({
    completeClose: (payload) =>
      payload.close_request_id === 'A'
        ? never.promise
        : { accepted: payload.allow, state: payload.allow ? 'closing' : 'canceled' },
  })
  const app = await mountApp({ hostCalls: host })
  app.state.exportBusy.value = true
  host.closeHost.begin('A')
  const a = app.state.onRequestClose('A')
  await settle()
  app.state.onCloseAborted('A', 'timeout')
  app.state.exportBusy.value = false
  // Bounded observation window for the retired A continuation to run.
  await new Promise((resolve) => setTimeout(resolve, 350))
  await settle()
  assert.equal(closeCallsFor(host, 'A').length, 0, 'the aborted A sends no allow/deny')
  assert.equal(app.state.closeLocked.value, false)
  assert.equal(app.state.activeCloseId.value, null)

  // Navigation connects while A's old bridge promise is still unanswered.
  let navRan = false
  const nav = await app.state.leaveForAction('settings', () => {
    navRan = true
    return 'left'
  })
  assert.equal(nav, 'left')
  assert.equal(navRan, true)
  assert.equal(app.state.view.value.name, 'settings')

  // The new close B reaches the host with allow=true and owns the final
  // closing; nothing further is ever sent for A.
  host.closeHost.begin('B')
  const b = app.state.onRequestClose('B')
  await waitUntil(() => closeCallsFor(host, 'B').length === 1, 'B allow')
  assert.equal(closeCallsFor(host, 'B')[0].payload.allow, true)
  await b
  assert.equal(app.state.closeFinalAllowed.value, true)
  assert.equal(app.state.activeCloseId.value, 'B')
  assert.equal(closeCallsFor(host, 'A').length, 0)
  ok('close: an abort during the native-save wait keeps A silent; navigation and B proceed')
}

async function testCloseAbortedDuringNativeSaveWaitKeepsSaveConsumed() {
  // The in-flight native save must still be consumed normally after the
  // abort (the export settles as saved), while the retired close stays
  // silent and navigation works afterwards.
  const never = deferred()
  const host = hostApi({
    completeClose: (payload) =>
      payload.close_request_id === 'A'
        ? never.promise
        : { accepted: payload.allow, state: payload.allow ? 'closing' : 'canceled' },
  })
  const app = await mountApp({ hostCalls: host })
  app.state.exportBusy.value = true
  host.closeHost.begin('A')
  void app.state.onRequestClose('A')
  await settle()
  app.state.onCloseAborted('A', 'timeout')
  assert.equal(app.state.exportBusy.value, true, 'the native save is still running')
  app.state.exportBusy.value = false
  await new Promise((resolve) => setTimeout(resolve, 350))
  assert.equal(closeCallsFor(host, 'A').length, 0)
  const nav = await app.state.leaveForAction('settings', () => 'left')
  assert.equal(nav, 'left')
  assert.equal(app.state.view.value.name, 'settings')
  ok('close: an abort during the native-save wait never discards the save window')
}

async function testCloseNewRequestFirstRetiresNativeSaveWait() {
  // Review §13.3: the host already timed out A and began B, but A's
  // close_aborted notification is delayed (here it never arrives). B is
  // delivered first while A still waits for the in-flight native save. When
  // the save ends, the replaced A must stay silent and the new B must reach
  // the host on its own — without the old abort or the old reply (R1).
  const hungA = deferred()
  const host = hostApi({
    completeClose: (payload) =>
      payload.close_request_id === 'A'
        ? hungA.promise // a regression would send this and hang
        : { accepted: payload.allow, state: payload.allow ? 'closing' : 'canceled' },
  })
  const app = await mountApp({ hostCalls: host })
  app.state.exportBusy.value = true
  host.closeHost.begin('A')
  const a = app.state.onRequestClose('A')
  await settle()
  // The host ended A (timeout) and its new request B arrives first.
  host.closeHost.begin('B')
  const b = app.state.onRequestClose('B')
  await settle()
  assert.equal(closeCallsFor(host, 'A').length, 0, 'A must not reach the bridge while waiting')
  assert.equal(closeCallsFor(host, 'B').length, 0, 'B still waits for the same native save')
  // The save ends; A resumes first but is replaced, B proceeds.
  app.state.exportBusy.value = false
  await waitUntil(() => closeCallsFor(host, 'B').length === 1, 'B allow')
  assert.equal(
    closeCallsFor(host, 'B')[0].payload.allow,
    true,
    'B must not be denied or occupied by the replaced A',
  )
  assert.equal(closeCallsFor(host, 'A').length, 0, 'the replaced A sends no allow/deny')
  assert.equal(app.state.closeFinalAllowed.value, true)
  assert.equal(app.state.activeCloseId.value, 'B')
  await b
  await a
  assert.equal(closeCallsFor(host, 'A').length, 0)
  assert.equal(app.state.closeFinalAllowed.value, true)
  ok('close: a host-replaced native-save wait stays silent; B first proceeds without the old abort')
}

async function testCloseNewRequestRetiresCompositionSettleWait() {
  // A already entered the coordinator and waits for the composition to
  // settle when the host (which already ended A) delivers B first. The
  // replaced IME wait is released by id (no old abort needed); B runs its own
  // path and A's settle completion later must not send anything (R1 §13.3).
  // B settles twice (the coordinator's check and the final check before the
  // freeze, R17): both are real bounds that must be released.
  const settles = []
  const editor = {
    isDirty: () => false,
    identity: () => 'p1:0',
    settle: () =>
      new Promise((resolve) => {
        settles.push(resolve)
      }),
    saveCurrent: async () => 'unchanged',
  }
  const host = hostApi()
  const app = await mountApp({ hostCalls: host, editor })
  host.closeHost.begin('A')
  const a = app.state.onRequestClose('A')
  await waitUntil(() => settles.length === 1, 'A settle pending')
  assert.equal(app.state.coordinator.isBusy(), true)
  host.closeHost.begin('B')
  const b = app.state.onRequestClose('B')
  await waitUntil(() => settles.length === 2, 'B settle pending')
  assert.equal(closeCallsFor(host, 'B').length, 0)
  // B's own settles finish while A's settle is still pending.
  settles[1]()
  await waitUntil(() => settles.length === 3, 'B final settle pending')
  settles[2]()
  await waitUntil(() => closeCallsFor(host, 'B').length === 1, 'B allow')
  assert.equal(
    closeCallsFor(host, 'B')[0].payload.allow,
    true,
    'B must not be denied by the replaced IME wait',
  )
  // A's old settle finishes even later: the replaced A stays silent.
  settles[0]()
  await a
  assert.equal(closeCallsFor(host, 'A').length, 0, 'the replaced A sends no allow/deny')
  await b
  assert.equal(app.state.closeFinalAllowed.value, true)
  assert.equal(app.state.activeCloseId.value, 'B')
  ok('close: a replaced IME-settle wait is released by the new id; A stays silent')
}

async function testCloseNewRequestRetiresCoordinatorSave() {
  // A is inside the close-triggered database save when the host (already
  // timed out A) delivers B first. The in-flight save is shared and consumed;
  // the replaced A never executes its old action nor sends allow/deny, and B
  // proceeds normally (R1 §13.3).
  const saveGate = deferred()
  let saveCalls = 0
  let dirty = true
  let inFlight = null
  const editor = {
    isDirty: () => dirty,
    identity: () => 'p1:0',
    saveCurrent: () => {
      if (!inFlight) {
        saveCalls += 1
        inFlight = saveGate.promise
      }
      return inFlight
    },
  }
  const host = hostApi()
  const app = await mountApp({ hostCalls: host, editor })
  host.closeHost.begin('A')
  const a = app.state.onRequestClose('A')
  await waitUntil(() => saveCalls === 1, 'A save started')
  host.closeHost.begin('B')
  const b = app.state.onRequestClose('B')
  await settle()
  assert.equal(closeCallsFor(host, 'B').length, 0)
  // The save completes: A is replaced and stays silent; B runs its own path.
  dirty = false
  saveGate.resolve('saved')
  await waitUntil(() => closeCallsFor(host, 'B').length === 1, 'B allow')
  assert.equal(closeCallsFor(host, 'B')[0].payload.allow, true)
  assert.equal(
    closeCallsFor(host, 'A').length,
    0,
    'the replaced A never executes its old action',
  )
  await a
  await b
  assert.equal(saveCalls, 1, 'the in-flight save is shared, not duplicated or discarded')
  assert.equal(app.state.closeFinalAllowed.value, true)
  ok('close: a replaced coordinator save is still consumed; the old action never runs and B proceeds')
}

async function testCloseNewRequestRetiresOldBridgeReplyWait() {
  // A already sent its allow and waits for a bridge reply that never returns;
  // the host (already timed out A) delivers B first. A duplicate for the same
  // id stays idempotent; B must not be denied or occupied by A's stranded
  // wait, and A's late closing reply must never touch B (R1 §13.3).
  const lateA = deferred()
  const host = hostApi({
    completeClose: (payload) =>
      payload.close_request_id === 'A'
        ? lateA.promise
        : { accepted: true, state: 'closing' },
  })
  const app = await mountApp({ hostCalls: host })
  host.closeHost.begin('A')
  const a = app.state.onRequestClose('A')
  await waitUntil(() => closeCallsFor(host, 'A').length === 1, 'A allow')
  assert.equal(app.state.closeLocked.value, true)
  await app.state.onRequestClose('A') // the same id stays idempotent
  assert.equal(closeCallsFor(host, 'A').length, 1)
  host.closeHost.begin('B')
  const b = app.state.onRequestClose('B')
  await waitUntil(() => closeCallsFor(host, 'B').length === 1, 'B allow')
  assert.equal(
    closeCallsFor(host, 'B')[0].payload.allow,
    true,
    'B must not be denied by the stranded A wait',
  )
  await b
  assert.equal(app.state.closeFinalAllowed.value, true)
  assert.equal(app.state.activeCloseId.value, 'B')
  // A's late closing reply arrives after B: B's terminal state and the final
  // closing stay untouched.
  lateA.resolve({ accepted: true, state: 'closing' })
  await a
  await settle()
  assert.equal(app.state.closeFinalAllowed.value, true)
  assert.equal(app.state.activeCloseId.value, 'B')
  assert.equal(
    closeCallsFor(host, 'A').length,
    1,
    'nothing further is ever sent for the replaced A',
  )
  ok('close: a replaced bridge wait is retired by the new id; its late reply never touches B')
}

async function testCloseDelayedAbortAfterNewRequestNeverTouchesB() {
  // The delayed abort for the already replaced A finally arrives before the
  // save ends: the stale notification must not freeze, occupy or deny B, and
  // B must still allow on its own (R1 §13.3).
  const hungA = deferred()
  const host = hostApi({
    completeClose: (payload) =>
      payload.close_request_id === 'A'
        ? hungA.promise
        : { accepted: payload.allow, state: payload.allow ? 'closing' : 'canceled' },
  })
  const app = await mountApp({ hostCalls: host })
  app.state.exportBusy.value = true
  host.closeHost.begin('A')
  void app.state.onRequestClose('A')
  await settle()
  host.closeHost.begin('B')
  void app.state.onRequestClose('B')
  await settle()
  app.state.onCloseAborted('A', 'timeout') // the delayed stale abort arrives
  await settle()
  assert.equal(app.state.closeLocked.value, false, 'the stale abort must not freeze the page')
  assert.equal(closeCallsFor(host, 'A').length, 0)
  assert.equal(closeCallsFor(host, 'B').length, 0)
  app.state.exportBusy.value = false
  await waitUntil(() => closeCallsFor(host, 'B').length === 1, 'B allow')
  assert.equal(closeCallsFor(host, 'B')[0].payload.allow, true)
  assert.equal(closeCallsFor(host, 'A').length, 0)
  assert.equal(app.state.closeFinalAllowed.value, true)
  assert.equal(app.state.activeCloseId.value, 'B')
  ok('close: a delayed abort for the replaced A never touches the new B request')
}

async function testCloseDelayedOldRequestNeverRetiresCurrentB() {
  // Review §14.3: the host begins A but A's request_close notification is
  // delayed; A times out and its abort arrives first (the page never saw A);
  // B begins and is delivered first; the old request_close(A) then arrives
  // while B waits for the in-flight native save. The page must confirm the
  // host authority instead of trusting arrival order: A stays silent and
  // never retires B; a duplicated late A is ignored the same way; the save
  // ending allows B on its own.
  const host = hostApi({
    completeClose: (payload) => ({
      accepted: payload.allow,
      state: payload.allow ? 'closing' : 'canceled',
    }),
  })
  const app = await mountApp({ hostCalls: host })
  app.state.exportBusy.value = true
  // The host timed A out before its notification was ever delivered.
  host.closeHost.begin('A')
  host.closeHost.end('A', 'canceled')
  app.state.onCloseAborted('A', 'timeout') // abort(A) arrives first
  await settle()
  assert.equal(app.state.closeLocked.value, false, 'the stray abort must not freeze')
  // The user closes again: the host begins B and its notification arrives.
  host.closeHost.begin('B')
  const b = app.state.onRequestClose('B')
  await settle()
  assert.equal(closeCallsFor(host, 'B').length, 0, 'B waits for the native save')
  // The old A notification finally arrives (delayed) — and then again.
  await app.state.onRequestClose('A')
  assert.equal(app.state.openCloseIds.has('A'), false, 'the stale A is never handled')
  await app.state.onRequestClose('A')
  assert.equal(app.state.openCloseIds.has('A'), false, 'a repeated stale A is ignored too')
  assert.equal(closeCallsFor(host, 'A').length, 0, 'the stale A stays silent')
  assert.equal(closeCallsFor(host, 'B').length, 0, 'the stale A must not retire B')
  assert.equal(app.state.openCloseIds.has('B'), true, 'B keeps being handled')
  // The save ends: B allows on its own; A never sends anything.
  app.state.exportBusy.value = false
  await waitUntil(() => closeCallsFor(host, 'B').length === 1, 'B allow')
  assert.equal(closeCallsFor(host, 'B')[0].payload.allow, true)
  assert.equal(closeCallsFor(host, 'A').length, 0)
  assert.equal(app.state.closeFinalAllowed.value, true)
  assert.equal(app.state.activeCloseId.value, 'B')
  await b
  ok('close: a delayed old request never retires the current B and stays silent (R1 §14.3)')
}

async function testCloseStaleRequestArrivingFirstIsRejected() {
  // The same stale A can also arrive *before* B's notification (its abort was
  // lost entirely). The host is already on B: A must be rejected by the
  // authority check and never be handled at all; B proceeds normally.
  const host = hostApi({
    completeClose: (payload) => ({
      accepted: payload.allow,
      state: payload.allow ? 'closing' : 'canceled',
    }),
  })
  const app = await mountApp({ hostCalls: host })
  app.state.exportBusy.value = true
  host.closeHost.begin('B') // A already timed out at the host; its abort was lost
  await app.state.onRequestClose('A')
  assert.equal(app.state.openCloseIds.has('A'), false, 'the stale A is never handled')
  assert.equal(app.state.coordinator.isBusy(), false)
  assert.equal(closeCallsFor(host, 'A').length, 0)
  const b = app.state.onRequestClose('B')
  await settle()
  assert.equal(app.state.openCloseIds.has('B'), true, 'the current B is handled')
  app.state.exportBusy.value = false
  await waitUntil(() => closeCallsFor(host, 'B').length === 1, 'B allow')
  assert.equal(closeCallsFor(host, 'B')[0].payload.allow, true)
  assert.equal(closeCallsFor(host, 'A').length, 0)
  await b
  assert.equal(app.state.closeFinalAllowed.value, true)
  ok('close: a stale request arriving first is rejected; the current B proceeds (R1 §14.3)')
}

async function testCloseUnconfirmedRequestAuthorityStaysSilent() {
  // If the host authority cannot be confirmed (lost queries), the incoming
  // request must not act and must not retire anything: staying silent is the
  // only safe interpretation (R1 §14.3).
  const host = hostApi({
    completeClose: (payload) => ({
      accepted: payload.allow,
      state: payload.allow ? 'closing' : 'canceled',
    }),
  })
  host.api.get_close_state = async () => {
    throw new Error('authority query lost')
  }
  const app = await mountApp({ hostCalls: host })
  app.state.exportBusy.value = true
  host.closeHost.begin('B')
  await app.state.onRequestClose('B')
  assert.equal(app.state.openCloseIds.has('B'), false, 'no handling without authority')
  assert.equal(app.state.closeLocked.value, false, 'no freeze without authority')
  assert.equal(closeCallsFor(host, 'B').length, 0)
  await app.state.onRequestClose('A')
  assert.equal(app.state.openCloseIds.has('A'), false)
  assert.equal(closeCallsFor(host, 'A').length, 0)
  ok('close: an unconfirmed request authority stays silent without retiring anything')
}

async function testCloseSaveEndingDuringNewRequestVerificationKeepsReplacedASilent() {
  // A already waits for its close-triggered database save when the host
  // (already timed A out) delivers B. The save resolves while B's authority
  // confirmation is still in flight: the pending-verification gate must hold
  // A's decisive allow until B is confirmed and has retired it, so the
  // replaced A can never slip through and emit an allow/deny (R1 §14.3).
  const hungA = deferred()
  const saveGate = deferred()
  let dirty = true
  let saveCalls = 0
  const editor = {
    isDirty: () => dirty,
    identity: () => 'p1:0',
    saveCurrent: () => {
      if (!saveCalls) {
        saveCalls += 1
        return saveGate.promise
      }
      return Promise.resolve('unchanged')
    },
  }
  const host = hostApi({
    completeClose: (payload) =>
      payload.close_request_id === 'A'
        ? hungA.promise
        : { accepted: payload.allow, state: payload.allow ? 'closing' : 'canceled' },
  })
  const app = await mountApp({ hostCalls: host, editor })
  host.closeHost.begin('A')
  const a = app.state.onRequestClose('A')
  await waitUntil(() => saveCalls === 1, 'A save started')
  host.closeHost.begin('B') // the host already ended A
  const b = app.state.onRequestClose('B')
  // No yield: the save resolves before B's confirmation round has settled.
  dirty = false
  saveGate.resolve('saved')
  await waitUntil(() => closeCallsFor(host, 'B').length === 1, 'B allow')
  assert.equal(closeCallsFor(host, 'B')[0].payload.allow, true)
  await settle()
  assert.equal(closeCallsFor(host, 'A').length, 0, 'the gated A never slips through')
  await a
  await b
  assert.equal(app.state.closeFinalAllowed.value, true)
  assert.equal(app.state.activeCloseId.value, 'B')
  ok('close: a save ending during the new request verification keeps the replaced A silent')
}

async function testCloseLateFinalConfirmationNeverRetiresCurrentB() {
  // Review §15.3: A's first ``pending`` answer arrived and its second
  // ``pending`` answer was *produced* while A was still the host's current
  // request, but it is delivered only after the host moved on to B and B was
  // already confirmed. The stale final answer must be rejected by the host
  // generation binding: A stays silent and never retires B — with or without
  // the old abort notification. The current counterexample lets A act and
  // deny B (A allow=1, B allow=0).
  for (const deliverAbort of [true, false]) {
    const secondA = deferred()
    let aQueries = 0
    const host = hostApi()
    const realQuery = host.api.get_close_state
    host.api.get_close_state = async (payload) => {
      const answer = await realQuery(payload)
      if (payload.close_request_id === 'A' && (aQueries += 1) === 2) {
        await secondA.promise
      }
      return answer
    }
    const app = await mountApp({ hostCalls: host })
    app.state.exportBusy.value = true
    host.closeHost.begin('A')
    const a = app.state.onRequestClose('A')
    await waitUntil(() => aQueries === 2, 'A second pending produced')
    host.closeHost.end('A', 'canceled')
    if (deliverAbort) app.state.onCloseAborted('A', 'timeout')
    host.closeHost.begin('B')
    const b = app.state.onRequestClose('B')
    await waitUntil(() => app.state.openCloseIds.has('B'), 'B confirmed')
    // B is confirmed; the stale A answer is delivered only now.
    secondA.resolve()
    await settle()
    app.state.exportBusy.value = false
    await Promise.all([a, b])
    const aCalls = closeCallsFor(host, 'A')
    const bCalls = closeCallsFor(host, 'B')
    assert.equal(
      aCalls.length,
      0,
      `the stale A stays silent (abort delivered=${deliverAbort})`,
    )
    assert.equal(bCalls.length, 1, 'B alone answers the host')
    assert.equal(bCalls[0].payload.allow, true)
    assert.equal(host.closeHost.state, 'closing', 'B really closed the host request')
    assert.equal(app.state.closeFinalAllowed.value, true)
    assert.equal(app.state.activeCloseId.value, 'B')
  }
  ok('close: a late final confirmation never retires the current B (R1 §15.3)')
}

async function testCloseThreeGenerationsOnlyNewestActs() {
  // Three host generations A < B < C: A's final confirmation answer is held
  // (produced while A was current), B is confirmed but replaced by C before
  // it can act, and the stale answers are delivered only afterwards. Only the
  // newest generation may act: A and B stay silent, C alone allows.
  const secondA = deferred()
  let aQueries = 0
  const host = hostApi()
  const realQuery = host.api.get_close_state
  host.api.get_close_state = async (payload) => {
    const answer = await realQuery(payload)
    if (payload.close_request_id === 'A' && (aQueries += 1) === 2) {
      await secondA.promise
    }
    return answer
  }
  const app = await mountApp({ hostCalls: host })
  app.state.exportBusy.value = true
  host.closeHost.begin('A')
  const a = app.state.onRequestClose('A')
  await waitUntil(() => aQueries === 2, 'A second pending produced')
  host.closeHost.begin('B')
  const b = app.state.onRequestClose('B')
  await waitUntil(() => app.state.openCloseIds.has('B'), 'B confirmed')
  assert.equal(app.state.exportBusy.value, true, 'B waits for the native save')
  // The host moves on to C while A's answer is still held and B waits.
  host.closeHost.begin('C')
  const c = app.state.onRequestClose('C')
  await waitUntil(() => app.state.abortedCloseIds.has('B'), 'C retired B')
  secondA.resolve()
  await settle()
  app.state.exportBusy.value = false
  await Promise.all([a, b, c])
  assert.equal(closeCallsFor(host, 'A').length, 0, 'the stale A stays silent')
  assert.equal(closeCallsFor(host, 'B').length, 0, 'the replaced B stays silent')
  const cCalls = closeCallsFor(host, 'C')
  assert.equal(cCalls.length, 1, 'the newest C alone answers the host')
  assert.equal(cCalls[0].payload.allow, true)
  assert.equal(host.closeHost.state, 'closing')
  assert.equal(app.state.closeFinalAllowed.value, true)
  assert.equal(app.state.activeCloseId.value, 'C')
  ok('close: three generations — only the newest confirmed request acts (R1 §15.3)')
}

async function testCloseStaleConfirmationWithoutGenerationStaysSilent() {
  // An answer that carries ``pending`` but no host generation can never
  // authorise a close: the binding to the host's authoritative old/new
  // relationship is missing, so the page stays silent.
  const host = hostApi()
  host.api.get_close_state = async (payload) => {
    host.calls.push({ name: 'get_close_state', payload })
    return { state: 'pending' }
  }
  const app = await mountApp({ hostCalls: host })
  host.closeHost.begin('A')
  await app.state.onRequestClose('A')
  assert.equal(closeCallsFor(host, 'A').length, 0)
  assert.equal(app.state.closeLocked.value, false)
  assert.equal(app.state.closeFinalAllowed.value, false)
  ok('close: a pending answer without a host generation stays silent (R1 §15.3)')
}

async function testCloseFreezeBlocksNavigationUntilExplicitResult() {
  const app = await mountApp({})
  // An unresolved close keeps the freeze (communication failure is not an
  // explicit unknown): every shell navigation stays blocked.
  app.state.freezeForClose('F1')
  const blocked = await app.state.leaveForAction('settings', () => {
    throw new Error('navigation must not run while the close is unresolved')
  })
  assert.equal(blocked, 'stayed')
  assert.notEqual(app.state.view.value.name, 'settings')
  app.state.openEditorFromWorkbench('2026-09-16', 'open', 'p9')
  assert.notEqual(app.state.view.value.name, 'editor')
  // An explicit host result releases the freeze; navigation works again.
  app.state.onCloseAborted('F1', 'timeout')
  await app.state.leaveForAction('settings', () => 'left')
  assert.equal(app.state.view.value.name, 'settings')
  ok('close freeze: shell navigation blocked until an explicit result releases it')
}

async function mountWorkbench({ frozen = false } = {}) {
  const harness = new Harness({
    overrides: {
      '../client': {
        apiGet: async () => ({ items: [] }),
        ApiError,
        pathSegment: (value) => encodeURIComponent(value),
      },
    },
  })
  const { state, emitted } = harness.setup('views/WorkbenchView.vue', {
    context: contextFixture(),
    frozen,
  })
  return { state, emitted }
}

async function testWorkbenchCollaborationEntryTargetsFocusedSettings() {
  const app = await mountApp({})
  app.state.view.value = { name: 'workbench' }
  await app.state.goModule('collaboration')
  assert.equal(app.state.view.value.name, 'settings')
  assert.equal(app.state.view.value.section, 'collaboration')
  await app.state.goModule('settings')
  assert.equal(app.state.view.value.name, 'settings')
  assert.equal(app.state.view.value.section, undefined)
  ok('settings: top-level collaboration entry reuses the normal settings route')
}

async function testDirectCollaborationSettingsUsesLeaveGuard() {
  const app = await mountApp({})
  app.state.view.value = { name: 'settings' }
  app.state.settingsDraftActive.value = true
  const blocked = await app.state.leaveForAction('settings', () =>
    app.state.goSettings('collaboration'),
  )
  assert.equal(blocked, 'stayed')
  assert.equal(app.state.view.value.name, 'settings')
  assert.equal(app.state.view.value.section, undefined)
  app.state.settingsDraftActive.value = false
  const left = await app.state.leaveForAction('settings', () =>
    app.state.goSettings('collaboration'),
  )
  assert.equal(left, 'left')
  assert.equal(app.state.view.value.name, 'settings')
  assert.equal(app.state.view.value.section, 'collaboration')
  app.state.onSettingsSection(null)
  assert.equal(app.state.view.value.name, 'settings')
  assert.equal(app.state.view.value.section, undefined)
  ok('settings: direct collaboration entry reuses the leave guard and section route')
}

async function testSettingsBlockedNoticeScrollsOnlyOnRefusal() {
  const scrolls = []
  const notice = {
    scrollIntoView: (options) => scrolls.push(options),
  }
  const documentStub = {
    querySelector: (selector) =>
      selector === '[data-d1="blocked-draft-notice"]' ? notice : null,
  }
  const app = await mountApp({ document: documentStub })
  app.state.view.value = { name: 'settings' }
  app.state.settingsDraftActive.value = true
  app.state.settingsDraftTargets.value = [{ kind: 'new-term' }]
  const outcome = await app.state.leaveForAction('calendar', () => {
    throw new Error('the blocked leave must not run')
  })
  await settle()
  assert.equal(outcome, 'stayed')
  assert.equal(app.state.view.value.name, 'settings')
  assert.equal(scrolls.length, 1, 'the refused leave scrolls the existing notice into view')
  assert.equal(scrolls[0].block, 'center')
  // Draft target refresh is not a refusal: it must not fight the teacher's scroll.
  app.state.settingsDraftTargets.value = [{ kind: 'class' }]
  await settle()
  assert.equal(scrolls.length, 1)
  ok('settings: a refused leave reveals the existing notice once; edits do not re-scroll')
}

async function testCloseFreezeDisablesWorkbenchInteraction() {
  const { state, emitted } = await mountWorkbench({ frozen: true })
  const day = {
    date: '2026-09-15',
    effective_state: 'teaching',
    date_eligible: true,
    existing_plan_id: 'p1',
    term_id: 't1',
    week_number: 3,
    weekday: 2,
    reason: '',
  }
  state.clickDay(day)
  state.openListItem({
    id: 'p1',
    plan_date: '2026-09-15',
    week_number: 3,
    current_content_version: 1,
  })
  state.selectTerm('t1')
  await settle()
  assert.equal(emitted.length, 0)
  assert.equal(state.termFilter.value, null)
  ok('close freeze: workbench day/list/term interactions are disabled')
}

async function testCloseFreezeDisablesSettingsCommit() {
  const { state, posts, emitted } = await mountSettings({
    context: vue.reactive(contextFixture()),
    frozen: true,
    postImpl: async () => {
      throw new Error('no request may leave the settings while frozen')
    },
  })
  state.profileName.value = '冻结期间输入'
  await state.previewChange({
    kind: 'profile',
    display_name: 'X',
    school_name: null,
  })
  await state.applyPreview()
  state.backToWorkbench()
  state.cancelDraft()
  await settle()
  assert.equal(posts.length, 0)
  assert.equal(
    emitted.filter((event) => event[0] === 'leave').length,
    0,
    'the frozen settings page must not navigate away',
  )
  ok('close freeze: settings preview/apply/cancel/leave are disabled (no new drafts)')
}

// ---------------------------------------------------------------------------
// EditorView.vue: indeterminate never re-PATCHes (R2)
// ---------------------------------------------------------------------------

async function mountEditor({ patchImpl, getImpl }) {
  const patchCalls = []
  const harness = new Harness({
    overrides: {
      '../client': {
        apiGet: async (path) => {
          if (getImpl) return getImpl(path)
          return planFixture()
        },
        apiPatch: async (path, body) => {
          patchCalls.push({ path, body })
          return patchImpl(path, body)
        },
        apiPost: async () => planFixture(),
        ApiError,
        pathSegment: (value) => encodeURIComponent(value),
      },
    },
  })
  const { state } = harness.setup('views/EditorView.vue', {
    context: contextFixture(),
    planDate: '2026-09-15',
    initialMode: 'open',
    planId: 'p1',
    frozen: false,
  })
  await state.load()
  return { harness, state, patchCalls }
}

async function testIndeterminateNeverResendsOnLeave() {
  let attempts = 0
  const updated = planFixture({
    current_content_version: 2,
    content: {
      id: 'cc2',
      version: 2,
      raw_lesson_plan: '传输失败的输入',
      split_baseline: null,
      adopted_content: {},
      editor_id: 'u1',
      created_at: 'x',
    },
  })
  const { state, patchCalls } = await mountEditor({
    patchImpl: async () => {
      attempts += 1
      if (attempts === 1) throw new ApiError(0, '网络请求异常')
      return updated
    },
    getImpl: async () => {
      // The server never received this submission; reconciliation finds the
      // original version.
      return planFixture()
    },
  })
  state.rawLessonPlan.value = '传输失败的输入'
  const first = await state.saveCurrent()
  assert.equal(first, 'indeterminate')
  assert.equal(patchCalls.length, 1)

  // A leave/manual retry while indeterminate must not silently PATCH again.
  const second = await state.saveCurrent()
  assert.equal(second, 'indeterminate')
  assert.equal(patchCalls.length, 1, 'no implicit re-PATCH while indeterminate')
  assert.equal(state.phase.value, 'save_failed')

  // The explicit reconcile reads the server; the submission was not saved
  // and the local draft is kept for the explicit conflict flow.
  await state.reconcileIndeterminate()
  assert.equal(state.phase.value, 'conflict')
  assert.equal(state.dirty.value, true)

  // The explicit conflict resubmission is the allowed new write, still
  // carrying the original expected version.
  await state.resubmitWithLatest()
  assert.equal(patchCalls.length, 2)
  assert.equal(patchCalls[1].body.expected_content_version, 1)
  assert.equal(state.phase.value, 'ready')
  assert.equal(state.dirty.value, false)
  ok('editor: indeterminate keeps the draft, never resends, explicit flow saves')
}

async function testIndeterminateReconcileAdoptsCommittedSubmission() {
  let reads = 0
  const { state, patchCalls } = await mountEditor({
    patchImpl: async () => {
      throw new ApiError(0, '网络请求异常')
    },
    getImpl: async () => {
      reads += 1
      if (reads === 1) return planFixture() // initial load: before the submit
      // The submission actually committed server-side.
      return planFixture({
        current_content_version: 2,
        content: {
          id: 'cc2',
          version: 2,
          raw_lesson_plan: '已提交的内容',
          split_baseline: null,
          adopted_content: {},
          editor_id: 'u1',
          created_at: 'x',
        },
      })
    },
  })
  state.rawLessonPlan.value = '已提交的内容'
  assert.equal(await state.saveCurrent(), 'indeterminate')
  assert.equal(patchCalls.length, 1)
  await state.reconcileIndeterminate()
  assert.equal(state.phase.value, 'ready')
  assert.equal(state.dirty.value, false)
  assert.equal(state.plan.value.current_content_version, 2)
  // After reconciliation the editor is clean: a leave emits no new PATCH.
  assert.equal(await state.saveCurrent(), 'unchanged')
  assert.equal(patchCalls.length, 1)
  ok('editor: reconcile adopts the committed submission as the new baseline')
}

async function testCleanCompositionSaveWaitsForFinalText() {
  // R15: a clean-looking page must still settle the active composition
  // before deciding "unchanged"; the final text is saved, exactly once.
  const patchCalls = []
  const { state } = await mountEditor({
    patchImpl: async (path, body) => {
      patchCalls.push(body)
      return planFixture({
        current_content_version: 2,
        content: {
          id: 'cc2',
          version: 2,
          raw_lesson_plan: body.raw_lesson_plan,
          split_baseline: null,
          adopted_content: {},
          editor_id: 'u1',
          created_at: 'x',
        },
      })
    },
  })
  assert.equal(state.dirty.value, false)
  state.composing.value = true
  const first = state.saveCurrent()
  const second = state.saveCurrent()
  await settle()
  assert.equal(patchCalls.length, 0, 'no shortcut while the composition is active')
  assert.equal(state.phase.value, 'ready')
  // The composition ends and the final text reaches the model.
  state.composing.value = false
  state.rawLessonPlan.value = '组合最终文字'
  await vue.nextTick()
  assert.equal(await first, 'saved')
  assert.equal(await second, 'saved')
  assert.equal(patchCalls.length, 1, 'two saves share one wait and one PATCH')
  assert.equal(patchCalls[0].raw_lesson_plan, '组合最终文字')
  assert.equal(state.dirty.value, false)
  ok('editor: a clean page settles the composition before save (R15)')
}

// ---------------------------------------------------------------------------
// App.vue + real EditorView: R17 final-check window (review §15.2)
// ---------------------------------------------------------------------------

async function mountAppWithRealEditor({ hostCalls } = {}) {
  const editor = await mountEditor({
    patchImpl: async () => {
      throw new Error('unexpected save during the close-gate tests')
    },
  })
  const app = await mountApp({ hostCalls, editor: editor.state.bridge })
  app.state.view.value = {
    name: 'editor',
    planDate: '2026-09-15',
    mode: 'open',
    planId: 'p1',
  }
  // Mirror the real App template binding: the editor's ``frozen`` prop
  // follows the close freeze.
  vue.watch(
    app.state.closeLocked,
    (value) => {
      editor.state.props.frozen = value
    },
    { flush: 'sync' },
  )
  return { app, editor }
}

async function testCloseGateTimeoutStillRechecksBeforeAllow() {
  // R17 acceptance "等待失败／超时": the verification gate's bounded deadline
  // merely delays the final decision — it never skips it. Three stale A
  // verifications (every answer withheld, each exhausting its own
  // per-attempt limits ~4s) are delivered staggered so the gate stays busy
  // past its 10s bound; when the bound expires with a verification still in
  // flight, B must still settle and re-check the real editor before any
  // allow. The editor stays clean, so B allows on the current state — and
  // the stale verifications stay silent afterwards.
  const held = deferred()
  const host = hostApi()
  host.closeHost.begin('B')
  const realQuery = host.api.get_close_state
  host.api.get_close_state = async (payload) => {
    if (String(payload.close_request_id).startsWith('A')) await held.promise
    return realQuery(payload)
  }
  const { app, editor } = await mountAppWithRealEditor({ hostCalls: host })
  const started = Date.now()
  const stale = [app.state.onRequestClose('A1')]
  await waitUntil(() => app.state.verifyingCloseIds.has('A1'), 'A1 verifying')
  const current = app.state.onRequestClose('B')
  await waitUntil(
    () => app.state.coordinator.isBusy() && app.state.openCloseIds.has('B'),
    'B in the close gate',
  )
  // Keep the gate busy without an empty gap: A2 arrives while A1 still
  // verifies, A3 while A2 still verifies. Each exhaustion is ~4.1s, so the
  // last one outlives the 10s gate bound.
  while (Date.now() - started < 3000) {
    await new Promise((resolve) => setTimeout(resolve, 50))
  }
  assert.equal(app.state.verifyingCloseIds.has('A1'), true)
  stale.push(app.state.onRequestClose('A2'))
  while (Date.now() - started < 6500) {
    await new Promise((resolve) => setTimeout(resolve, 50))
  }
  assert.equal(
    app.state.verifyingCloseIds.size > 0,
    true,
    'the gate is still busy when A3 arrives',
  )
  stale.push(app.state.onRequestClose('A3'))
  while (closeCallsFor(host, 'B').length === 0 && Date.now() - started < 30000) {
    await new Promise((resolve) => setTimeout(resolve, 100))
  }
  const elapsed = Date.now() - started
  held.resolve()
  await Promise.all([...stale, current])
  await settle()
  assert.ok(
    elapsed >= 10000,
    `B waited for the bounded gate, not the verifications (${elapsed}ms)`,
  )
  const bCalls = closeCallsFor(host, 'B')
  assert.equal(bCalls.length, 1)
  assert.equal(bCalls[0].payload.allow, true)
  assert.equal(host.closeHost.state, 'closing')
  assert.equal(editor.state.dirty.value, false, 'the clean editor state is what allowed')
  for (const id of ['A1', 'A2', 'A3']) {
    assert.equal(closeCallsFor(host, id).length, 0, `${id} stays silent`)
  }
  ok('close gate: the bounded wait timeout still re-checks the editor before allow (R17)')
}

async function testCloseGateLateInputStaysAndKeepsInput() {
  // Review §15.2: the host's current request B is confirmed and its clean
  // check passed; B then waits in ``finishClose`` while an old A's query
  // replies are withheld. The page is still editable during that wait. New
  // input typed there must never be lost to an allow: after every wait the
  // final check must still see the real editor, so B stays and preserves the
  // text (the counterexample closes with dirty=true and zero PATCH).
  const heldStaleQuery = deferred()
  const host = hostApi()
  host.closeHost.begin('B')
  const realQuery = host.api.get_close_state
  host.api.get_close_state = async (payload) => {
    const answer = await realQuery(payload)
    if (payload.close_request_id === 'A') await heldStaleQuery.promise
    return answer
  }
  const { app, editor } = await mountAppWithRealEditor({ hostCalls: host })
  const stale = app.state.onRequestClose('A')
  const current = app.state.onRequestClose('B')
  await waitUntil(
    () => app.state.coordinator.isBusy() && app.state.openCloseIds.has('B'),
    'B in the close gate',
  )
  await new Promise((resolve) => setTimeout(resolve, 40))
  // The wait window is real and editable: no freeze, no allow yet.
  assert.equal(app.state.closeLocked.value, false)
  assert.equal(editor.state.editDisabled.value, false)
  assert.equal(editor.state.phase.value, 'ready')
  assert.equal(editor.state.dirty.value, false)
  assert.equal(closeCallsFor(host, 'B').length, 0)
  // Real editor input while B waits: the model and the editEpoch change.
  editor.state.rawLessonPlan.value = '等待关闭确认时新输入，必须保存或留页'
  editor.state.touchEpoch()
  await settle()
  assert.equal(editor.state.dirty.value, true)
  // The withheld stale A reply is delivered only now; B's gate releases.
  heldStaleQuery.resolve()
  await Promise.all([stale, current])
  const aCalls = closeCallsFor(host, 'A')
  const bCalls = closeCallsFor(host, 'B')
  assert.equal(aCalls.length, 0, 'the stale A stays silent')
  assert.equal(
    bCalls.filter((call) => call.payload.allow === true).length,
    0,
    'B must never allow while the real editor holds new unsaved input',
  )
  assert.equal(app.state.closeFinalAllowed.value, false)
  assert.equal(app.state.closeLocked.value, false)
  assert.equal(editor.state.dirty.value, true, 'the new input is preserved')
  assert.equal(
    editor.state.rawLessonPlan.value,
    '等待关闭确认时新输入，必须保存或留页',
  )
  assert.equal(
    editor.state.plan.value.current_content_version,
    1,
    'no PATCH was attempted for the new input in this close attempt',
  )
  // The pending host request was released explicitly (deny), not left open.
  assert.equal(
    bCalls.filter((call) => call.payload.allow === false).length,
    1,
    'the stayed close denies its pending request',
  )
  ok('close gate: new input during the final wait stays; nothing is lost (R17)')
}

async function testCloseGateCompositionInputSettlesBeforeDecision() {
  // R17 + R15: a composition started during the final wait must receive its
  // final input and Vue update before the close decision. The allow is never
  // sent while the composition or the committed text is unaccounted for.
  const heldStaleQuery = deferred()
  const host = hostApi()
  host.closeHost.begin('B')
  const realQuery = host.api.get_close_state
  host.api.get_close_state = async (payload) => {
    const answer = await realQuery(payload)
    if (payload.close_request_id === 'A') await heldStaleQuery.promise
    return answer
  }
  const { app, editor } = await mountAppWithRealEditor({ hostCalls: host })
  const stale = app.state.onRequestClose('A')
  const current = app.state.onRequestClose('B')
  await waitUntil(
    () => app.state.coordinator.isBusy() && app.state.openCloseIds.has('B'),
    'B in the close gate',
  )
  // The user starts a composition during the wait; the page still looks clean.
  editor.state.composing.value = true
  heldStaleQuery.resolve()
  // The stale A is rejected and B's gate releases, but the pending
  // composition keeps the allow in the page.
  await settle()
  await new Promise((resolve) => setTimeout(resolve, 120))
  assert.equal(editor.state.composing.value, true, 'the composition is still active')
  assert.equal(closeCallsFor(host, 'B').length, 0, 'no allow while composing')
  assert.equal(app.state.closeLocked.value, false, 'the page is not frozen yet')
  // The composition ends and the final text reaches the model.
  editor.state.composing.value = false
  editor.state.rawLessonPlan.value = '等待关闭确认时组合最终文字'
  editor.state.touchEpoch()
  await vue.nextTick()
  await Promise.all([stale, current])
  assert.equal(
    closeCallsFor(host, 'B').filter((call) => call.payload.allow === true).length,
    0,
    'the committed composition text is never lost to a close allow',
  )
  assert.equal(editor.state.dirty.value, true)
  assert.equal(editor.state.rawLessonPlan.value, '等待关闭确认时组合最终文字')
  assert.equal(app.state.closeFinalAllowed.value, false)
  assert.equal(app.state.closeLocked.value, false)
  ok('close gate: a composition in the final wait settles first and keeps its text (R17/R15)')
}

// ---------------------------------------------------------------------------
// SettingsView.vue: multi-region drafts (R3) and preview binding (R4)
// ---------------------------------------------------------------------------

async function mountSettings({
  context = contextFixture(),
  postImpl,
  frozen = false,
  promotion = null,
  document,
} = {}) {
  const posts = []
  const collaborationCalls = []
  const harness = new Harness({
    document,
    overrides: {
      '../client': {
        apiGet: async () => context,
        apiPost: async (path, body) => {
          posts.push({ path, body })
          return postImpl(path, body)
        },
        ApiError,
        pathSegment: (value) => encodeURIComponent(value),
      },
      '../collaboration': {
        createCollaborationApi: () => ({
          getPromotion: async () => {
            collaborationCalls.push('getPromotion')
            return promotion
          },
        }),
      },
    },
  })
  const { state, emitted, props } = harness.setup('views/SettingsView.vue', {
    context,
    frozen,
  })
  return { harness, state, emitted, posts, props, collaborationCalls }
}

async function testLatePreviewNeverRestoresOldConfirmation() {
  const pending = deferred()
  const { state } = await mountSettings({
    postImpl: () => pending.promise,
  })
  state.profileName.value = '李老师'
  const request = state.previewChange({
    kind: 'profile',
    display_name: '李老师',
    school_name: null,
  })
  await settle()
  // The user edits another region while the preview is in flight.
  state.schoolName.value = '新园所'
  await settle()
  pending.resolve({
    expected_config_version: 1,
    normalized_change: {
      kind: 'profile',
      display_name: '李老师',
      school_name: null,
    },
    changed: true,
    preview_token: 'old-token',
    expires_at: 'x',
    before: null,
    after: null,
    calendar_diff: [],
    impact: { retained_header_count: 0, affected_plans: [], counts: {} },
  })
  await request
  assert.equal(state.previewData.value, null, 'stale preview must not land')
  ok('settings: a late preview after input changes never restores confirmation')
}

async function testApplyRefusedWhenInputsChangedAfterConfirmation() {
  const { state, posts } = await mountSettings({
    postImpl: async (path) => {
      if (path.endsWith('/preview')) {
        return {
          expected_config_version: 1,
          normalized_change: {
            kind: 'profile',
            display_name: '李老师',
            school_name: '示范幼儿园',
          },
          changed: true,
          preview_token: 'token-1',
          expires_at: 'x',
          before: null,
          after: null,
          calendar_diff: [],
          impact: { retained_header_count: 0, affected_plans: [], counts: {} },
        }
      }
      throw new Error('apply must not be called')
    },
  })
  state.profileName.value = '李老师'
  await vue.nextTick()
  await state.previewChange({
    kind: 'profile',
    display_name: '李老师',
    school_name: '示范幼儿园',
  })
  assert.ok(state.previewData.value)

  // The user changes the input and immediately confirms (before the watcher
  // flush): the binding re-check must refuse the stale confirmation.
  state.profileName.value = '张老师'
  await state.applyPreview()
  assert.equal(posts.filter((post) => post.path.endsWith('/apply')).length, 0)
  assert.equal(state.previewData.value, null)
  assert.match(state.errorText.value, /重新预览/)
  ok('settings: apply re-checks the input binding and refuses stale confirmation')
}

async function testApplyMergesOnlyAppliedFieldsKeepingOtherDrafts() {
  const context = vue.reactive(contextFixture())
  const { state, posts, props } = await mountSettings({
    context,
    postImpl: async (path) => {
      if (path.endsWith('/preview')) {
        return {
          expected_config_version: 1,
          normalized_change: {
            kind: 'profile',
            display_name: '李老师',
            school_name: '示范幼儿园',
          },
          changed: true,
          preview_token: 'token-1',
          expires_at: 'x',
          before: null,
          after: null,
          calendar_diff: [],
          impact: { retained_header_count: 1, affected_plans: [], counts: {} },
        }
      }
      return {
        status: 'applied',
        request_id: 'req-1',
        config_version: 2,
        changed: true,
        affected_plan_ids: [],
        calendar_revision_id: null,
      }
    },
  })
  // Another region already has an unrelated draft.
  state.className.value = '本地班级草稿'
  state.profileName.value = '李老师'
  await vue.nextTick()
  await state.previewChange({
    kind: 'profile',
    display_name: '李老师',
    school_name: '示范幼儿园',
  })
  await vue.nextTick()
  await state.applyPreview()
  assert.equal(posts.filter((post) => post.path.endsWith('/apply')).length, 1)

  // The fresh context lands (the rename is now the confirmed base); the
  // parent swaps the prop value exactly like App.vue does with its ref.
  props.context = contextFixture({
    profile: { id: 'u1', display_name: '李老师' },
    school_name: '示范幼儿园',
    config_version: 2,
  })
  await settle()

  // The applied field adopted the confirmed value; the other region's draft
  // and any input typed during the apply are preserved.
  assert.equal(state.profileName.value, '李老师')
  assert.equal(state.className.value, '本地班级草稿')
  ok('settings: apply rebases only the applied fields and keeps other drafts')
}

async function testLateInputDuringApplyIsPreserved() {
  const applyGate = deferred()
  const context = vue.reactive(contextFixture())
  const { state, props } = await mountSettings({
    context,
    postImpl: async (path) => {
      if (path.endsWith('/preview')) {
        return {
          expected_config_version: 1,
          normalized_change: {
            kind: 'profile',
            display_name: '李老师',
            school_name: '示范幼儿园',
          },
          changed: true,
          preview_token: 'token-1',
          expires_at: 'x',
          before: null,
          after: null,
          calendar_diff: [],
          impact: { retained_header_count: 0, affected_plans: [], counts: {} },
        }
      }
      await applyGate.promise
      return {
        status: 'applied',
        request_id: 'req-1',
        config_version: 2,
        changed: true,
        affected_plan_ids: [],
        calendar_revision_id: null,
      }
    },
  })
  state.profileName.value = '李老师'
  await vue.nextTick()
  await state.previewChange({
    kind: 'profile',
    display_name: '李老师',
    school_name: '示范幼儿园',
  })
  const applying = state.applyPreview()
  await settle()
  // New input arrives while the apply is in flight.
  state.profileName.value = '应用期间的新输入'
  applyGate.resolve()
  await applying
  props.context = contextFixture({
    profile: { id: 'u1', display_name: '李老师' },
    config_version: 2,
  })
  await settle()
  assert.equal(state.profileName.value, '应用期间的新输入')
  assert.equal(state.draftActive.value, true)
  ok('settings: input typed during apply is preserved (not clobbered by the reload)')
}

async function testTermCreateApplyListsNewTermAndKeepsDrafts() {
  const context = vue.reactive(
    contextFixture({
      terms: [
        {
          id: 't1',
          name: '2026 年秋季学期',
          start_date: '2026-09-01',
          end_date: '2026-09-30',
          current_calendar_revision_id: 'r1',
        },
      ],
    }),
  )
  const { state, props } = await mountSettings({
    context,
    postImpl: async (path) => {
      if (path.endsWith('/preview')) {
        return {
          expected_config_version: 1,
          normalized_change: {
            kind: 'term_create',
            name: '十月学期',
            start_date: '2026-10-01',
            end_date: '2026-10-31',
          },
          changed: true,
          preview_token: 'token-1',
          expires_at: 'x',
          before: null,
          after: null,
          calendar_diff: [],
          impact: { retained_header_count: 0, affected_plans: [], counts: {} },
        }
      }
      return {
        status: 'applied',
        request_id: 'req-2',
        config_version: 2,
        changed: true,
        affected_plan_ids: [],
        calendar_revision_id: 'r2',
      }
    },
  })
  state.overrideReason.value = '其他区域草稿'
  state.newTermName.value = '十月学期'
  state.newTermRange.value = ['2026-10-01', '2026-10-31']
  await vue.nextTick()
  await state.previewChange({
    kind: 'term_create',
    name: '十月学期',
    start_date: '2026-10-01',
    end_date: '2026-10-31',
  })
  await vue.nextTick()
  await state.applyPreview()
  props.context = contextFixture({
    config_version: 2,
    terms: [
      {
        id: 't1',
        name: '2026 年秋季学期',
        start_date: '2026-09-01',
        end_date: '2026-09-30',
        current_calendar_revision_id: 'r1',
      },
      {
        id: 't2',
        name: '十月学期',
        start_date: '2026-10-01',
        end_date: '2026-10-31',
        current_calendar_revision_id: 'r2',
      },
    ],
  })
  await settle()
  assert.equal(state.newTermName.value, '')
  assert.equal(state.newTermRange.value.length, 0)
  assert.deepEqual(
    state.termForms.value.map((term) => term.id),
    ['t1', 't2'],
  )
  assert.equal(state.overrideReason.value, '其他区域草稿')
  ok('settings: term_create lists the new term, clears its draft, keeps others')
}

// ---------------------------------------------------------------------------
// SettingsView.vue: one-click ordinary confirm (#3)
// ---------------------------------------------------------------------------

function previewPayload(change, overrides = {}) {
  return {
    expected_config_version: 1,
    normalized_change: change,
    changed: true,
    preview_token: 'token-1',
    expires_at: 'x',
    before: null,
    after: null,
    calendar_diff: [],
    impact: { retained_header_count: 0, affected_plans: [], counts: {} },
    ...overrides,
  }
}

function appliedPayload(body) {
  return {
    status: 'applied',
    request_id: body.request_id,
    config_version: 2,
    changed: true,
    affected_plan_ids: [],
    calendar_revision_id: null,
  }
}

async function testOrdinaryConfirmPreviewThenOneApply() {
  const { state, posts, props } = await mountSettings({
    postImpl: async (path, body) => {
      if (path.endsWith('/preview')) return previewPayload(body.change)
      if (path.endsWith('/apply')) return appliedPayload(body)
      throw new Error(`unexpected ${path}`)
    },
  })
  state.profileName.value = '李老师'
  state.schoolName.value = '新园所'
  await vue.nextTick()
  await state.confirmChange({
    kind: 'profile',
    display_name: '李老师',
    school_name: '新园所',
  })
  assert.deepEqual(
    posts.map((post) => (post.path.endsWith('/preview') ? 'preview' : 'apply')),
    ['preview', 'apply'],
  )
  assert.equal(state.pendingConfirm.value, null)
  assert.equal(state.previewData.value, null, 'no ordinary preview card is rendered')
  assert.match(state.applyResultText.value, /新配置版本 2/)
  props.context = contextFixture({
    profile: { id: 'u1', display_name: '李老师' },
    school_name: '新园所',
    config_version: 2,
  })
  await settle()
  assert.equal(state.className.value, '中一班')
  assert.equal(state.draftActive.value, false)
  ok('#3 ordinary settings: one click previews then applies exactly once')
}
async function testTermUpdateConfirmPreviewThenApply() {
  const { state, posts } = await mountSettings({
    postImpl: async (path, body) => {
      if (path.endsWith('/preview')) return previewPayload(body.change)
      return appliedPayload(body)
    },
  })
  const form = state.termForms.value[0]
  form.end_date = '2026-10-31'
  await vue.nextTick()
  await state.confirmTermChange(form)
  assert.equal(posts.filter((post) => post.path.endsWith('/apply')).length, 1)
  assert.equal(posts[1].body.change.kind, 'term_update')
  assert.equal(posts[1].body.change.end_date, '2026-10-31')
  assert.deepEqual(posts[1].body.change, posts[0].body.change)
  ok('#3 term update: one click uses the same normalized change for apply')
}

async function testPromotionTermsFillOnlyExplicitReadAndUniqueRange() {
  const promotion = {
    class_id: 'c1',
    class_name: '中一班',
    grade: 'middle',
    version: 1,
    terms: [
      {
        term_id: 'online-1',
        name: '园所秋季学期',
        start_date: '2026-09-01',
        end_date: '2026-09-30',
      },
    ],
  }
  const { state, posts, collaborationCalls } = await mountSettings({
    postImpl: async () => { throw new Error('term read must not submit') },
    promotion,
  })
  state.collaborationPanelRef.value = {
    currentStatus: () => ({
      connected: true,
      teacher: { teacher_id: 'online-teacher', school_id: 'online-school' },
    }),
    draftTargets: () => [],
  }
  const form = state.termForms.value[0]
  await state.readPromotionTerms()
  assert.deepEqual(collaborationCalls, ['getPromotion'])
  assert.equal(form.name, '园所秋季学期')
  assert.equal(posts.length, 0)
  assert.match(state.promotionTermNotice.value, /未提交修改/)

  form.name = '教师自定义名称'
  await vue.nextTick()
  await state.readPromotionTerms()
  assert.equal(form.name, '教师自定义名称')
  assert.match(state.promotionTermNotice.value, /自定义名称/)
  assert.equal(posts.length, 0)

  state.collaborationPanelRef.value = {
    currentStatus: () => ({ connected: false, teacher: null }),
  }
  await state.readPromotionTerms()
  assert.match(state.errorText.value, /先连接在线班级/)
  assert.equal(collaborationCalls.length, 2)

  const noMatch = await mountSettings({
    postImpl: async () => { throw new Error('term read must not submit') },
    promotion: {
      class_id: 'c1',
      class_name: '中一班',
      grade: 'middle',
      version: 1,
      terms: [{
        term_id: 'online-2',
        name: '不同日期学期',
        start_date: '2026-10-01',
        end_date: '2026-10-31',
      }],
    },
  })
  noMatch.state.collaborationPanelRef.value = {
    currentStatus: () => ({
      connected: true,
      teacher: { teacher_id: 'online-teacher', school_id: 'online-school' },
    }),
  }
  const unmatchedForm = noMatch.state.termForms.value[0]
  const originalName = unmatchedForm.name
  await noMatch.state.readPromotionTerms()
  assert.equal(unmatchedForm.name, originalName)
  assert.match(noMatch.state.promotionTermNotice.value, /未找到/)
  assert.equal(noMatch.posts.length, 0)
  ok('settings: promotion terms are read only on explicit click, unique range match, and never submitted')
}
async function testPromotionTermsIgnoreLateForeignResponse() {
  const gate = deferred()
  const { state, posts } = await mountSettings({
    postImpl: async () => { throw new Error('term read must not submit') },
    promotion: gate.promise,
  })
  const form = state.termForms.value[0]
  const originalName = form.name
  state.collaborationPanelRef.value = {
    currentStatus: () => ({
      connected: true,
      teacher: { teacher_id: 'teacher-a', school_id: 'school-a' },
    }),
  }
  const reading = state.readPromotionTerms()
  await settle()
  state.collaborationPanelRef.value = {
    currentStatus: () => ({
      connected: true,
      teacher: { teacher_id: 'teacher-b', school_id: 'school-b' },
    }),
  }
  gate.resolve({
    class_id: 'c1',
    class_name: '中一班',
    grade: 'middle',
    version: 1,
    terms: [{
      term_id: 'online-1',
      name: '换园回包',
      start_date: '2026-09-01',
      end_date: '2026-09-30',
    }],
  })
  await reading
  assert.equal(form.name, originalName)
  assert.match(state.promotionTermNotice.value, /已忽略/)
  assert.equal(posts.length, 0)
  ok('settings: a late promotion response from another connected school is ignored')
}
async function testTermRenameDoesNotRewriteHistory() {
  const { state, posts } = await mountSettings({
    postImpl: async (path, body) => {
      if (path.endsWith('/preview')) return previewPayload(body.change)
      return appliedPayload(body)
    },
  })
  const form = state.termForms.value[0]
  form.name = '园所秋季学期'
  await vue.nextTick()
  await state.confirmTermChange(form)
  assert.equal(posts.length, 2)
  assert.equal('update_existing_documents' in posts[0].body.change, false)
  assert.equal('update_existing_documents' in posts[1].body.change, false)
  const source = fs.readFileSync(path.join(d1Dir, 'views', 'SettingsView.vue'), 'utf8')
  assert.match(source, /settings-term-history-hint/)
  assert.equal(source.includes('term-update-existing-documents'), false)
  ok('settings: term rename never rewrites old records and points to history re-save')
}async function testCalendarExceptionKeepsTwoStepPreview() {
  const { state } = await mountSettings({
    postImpl: async (path, body) => {
      if (path.endsWith('/preview')) return previewPayload(body.change)
      return appliedPayload(body)
    },
  })
  state.overrideDate.value = '2026-09-20'
  state.overrideReason.value = '调休上课'
  await vue.nextTick()
  await state.previewOverride()
  assert.ok(state.previewData.value, 'the exception preview stays two-step')
  assert.equal(state.pendingConfirm.value, null)
  ok('#3 calendar exception keeps the existing two-step preview')
}
async function testChangedInputDuringOneClickPreviewSendsNoApply() {
  const gate = deferred()
  const { state, posts } = await mountSettings({
    postImpl: (path) => {
      if (path.endsWith('/preview')) return gate.promise
      throw new Error('apply must not run after changed input')
    },
  })
  state.profileName.value = '李老师'
  state.schoolName.value = '示范幼儿园'
  await vue.nextTick()
  const request = state.confirmChange({
    kind: 'profile',
    display_name: '李老师',
    school_name: '示范幼儿园',
  })
  await settle()
  state.schoolName.value = '预览期间的新园所'
  gate.resolve(previewPayload({
    kind: 'profile',
    display_name: '李老师',
    school_name: '示范幼儿园',
  }))
  await request
  assert.equal(posts.filter((post) => post.path.endsWith('/apply')).length, 0)
  assert.equal(state.pendingConfirm.value, null)
  assert.equal(state.previewData.value, null)
  ok('#3 changed input during preview discards the stale response before apply')
}
async function testOneClickKnownConflictKeepsDraft() {
  const { state, posts } = await mountSettings({
    postImpl: async (path) => {
      if (path.endsWith('/preview')) {
        throw new ApiError(409, '版本冲突', 'CONFIG_VERSION_CONFLICT')
      }
      throw new Error('apply must not run after a known conflict')
    },
  })
  state.className.value = '冲突期间保留的班级草稿'
  await vue.nextTick()
  await state.confirmChange({
    kind: 'profile',
    display_name: '李老师',
    school_name: '示范幼儿园',
  })
  assert.equal(posts.filter((post) => post.path.endsWith('/apply')).length, 0)
  assert.equal(state.pendingConfirm.value, null)
  assert.match(state.errorText.value, /配置已被其他操作更新/)
  assert.equal(state.className.value, '冲突期间保留的班级草稿')
  ok('#3 known conflict is distinct from unknown: no apply, draft kept')
}
async function testOneClickUnknownKeepsSameRequestAndRetries() {
  const gate = deferred()
  const applies = []
  const { state } = await mountSettings({
    postImpl: async (path, body) => {
      if (path.endsWith('/preview')) return previewPayload(body.change)
      applies.push(body)
      if (applies.length === 1) {
        await gate.promise
        throw new ApiError(0, 'network reset')
      }
      return appliedPayload(body)
    },
  })
  state.profileName.value = '李老师'
  state.schoolName.value = '示范幼儿园'
  await vue.nextTick()
  const request = state.confirmChange({
    kind: 'profile',
    display_name: '李老师',
    school_name: '示范幼儿园',
  })
  await waitUntil(
    () => state.pendingConfirm.value !== null,
    'one-click apply reached the unresolved gate',
  )
  state.className.value = '提交后的独立班级草稿'
  gate.resolve()
  await request
  assert.equal(state.pendingConfirm.value !== null, true, 'unknown keeps the request')
  assert.equal(state.draftActive.value, true)
  assert.match(state.errorText.value, /提交结果未知/)
  // The user leaves/cancels while unresolved: neither may discard the request.
  state.backToWorkbench()
  state.cancelDraft()
  assert.equal(state.pendingConfirm.value !== null, true)
  await state.retryPendingConfirm()
  assert.equal(applies.length, 2)
  assert.equal(applies[1].request_id, applies[0].request_id)
  assert.deepEqual(applies[1].change, applies[0].change)
  assert.equal(applies[1].preview_token, applies[0].preview_token)
  assert.equal(state.pendingConfirm.value, null)
  assert.equal(state.className.value, '提交后的独立班级草稿')
  ok('#3 unknown keeps one immutable request; same-request retry keeps later drafts')
}
async function testOneClickUnknownReceiptQueryNeverClearsMismatch() {
  const applies = []
  const { state } = await mountSettings({
    postImpl: async (path, body) => {
      if (path.endsWith('/preview')) return previewPayload(body.change)
      applies.push(body)
      throw new ApiError(0, 'network reset')
    },
  })
  state.profileName.value = '李老师'
  await vue.nextTick()
  await state.confirmChange({
    kind: 'profile',
    display_name: '李老师',
    school_name: '示范幼儿园',
  })
  assert.equal(applies.length, 1)
  assert.equal(state.pendingConfirm.value !== null, true)
  await state.queryPendingConfirm()
  // mountSettings answers GET with the context fixture, which is not an apply
  // receipt for this request: it must stay unresolved.
  assert.equal(state.pendingConfirm.value !== null, true)
  assert.match(state.errorText.value, /回执/)
  ok('#3 a mismatched/non-receipt query never clears the unresolved request')
}
async function testOneClickUnknownReceiptQueryResolvesSameRequest() {
  const applies = []
  let receipt = null
  const harness = new Harness({
    overrides: {
      '../client': {
        apiGet: async (path) => {
          if (String(path).includes('/operations/')) return receipt
          return contextFixture()
        },
        apiPost: async (path, body) => {
          if (path.endsWith('/preview')) return previewPayload(body.change)
          applies.push(body)
          if (!receipt) {
            receipt = {
              status: 'applied',
              request_id: body.request_id,
              config_version: 2,
              changed: true,
              affected_plan_ids: [],
              calendar_revision_id: null,
            }
            throw new ApiError(0, 'network reset')
          }
          return appliedPayload(body)
        },
        ApiError,
        pathSegment: (value) => encodeURIComponent(value),
      },
    },
  })
  const { state } = harness.setup('views/SettingsView.vue', {
    context: contextFixture(),
    frozen: false,
  })
  state.className.value = '独立班级草稿'
  state.profileName.value = '李老师'
  await vue.nextTick()
  await state.confirmChange({
    kind: 'profile',
    display_name: '李老师',
    school_name: '示范幼儿园',
  })
  assert.equal(applies.length, 1)
  assert.equal(state.pendingConfirm.value !== null, true)
  await state.queryPendingConfirm()
  assert.equal(state.pendingConfirm.value, null)
  assert.match(state.applyResultText.value, /新配置版本 2/)
  assert.equal(state.className.value, '独立班级草稿')
  ok('#3 the existing receipt query resolves the same request and keeps the draft')
}
async function mountSettingsWithReload({ context = vue.reactive(contextFixture()), postImpl }) {
  const harness = new Harness({
    overrides: {
      '../client': {
        apiGet: async () => context,
        apiPost: async (path, body) => postImpl(path, body),
        ApiError,
        pathSegment: (value) => encodeURIComponent(value),
      },
    },
  })
  const component = harness.loadSfc('views/SettingsView.vue')
  const emitted = []
  const reloads = []
  const props = vue.reactive({
    context,
    frozen: false,
    reloadContext: () => new Promise((resolve, reject) => reloads.push({ resolve, reject })),
  })
  const state = component.setup(props, {
    expose() {},
    emit: (...args) => emitted.push(args),
  })
  return { harness, state, props, emitted, reloads }
}
async function testSecondOrdinaryConfirmWaitsForCommittedContext() {
  const context = vue.reactive(contextFixture())
  const previews = []
  const applies = []
  const { state, reloads } = await mountSettingsWithReload({
    context,
    postImpl: async (path, body) => {
      if (path.endsWith('/preview')) {
        previews.push(body)
        if (body.expected_config_version !== context.config_version) {
          throw new ApiError(409, '版本冲突', 'CONFIG_VERSION_CONFLICT')
        }
        return previewPayload(body.change, { expected_config_version: body.expected_config_version })
      }
      applies.push(body)
      if (body.expected_config_version !== context.config_version) {
        throw new ApiError(409, '版本冲突', 'CONFIG_VERSION_CONFLICT')
      }
      context.config_version += 1
      context.profile.display_name = body.change.display_name
      context.school_name = body.change.school_name
      return {
        status: 'applied',
        request_id: body.request_id,
        config_version: context.config_version,
        changed: true,
        affected_plan_ids: [],
        calendar_revision_id: null,
      }
    },
  })
  state.profileName.value = '延迟期间第一次设置'
  state.schoolName.value = '合成园所'
  await vue.nextTick()
  const first = state.confirmChange({
    kind: 'profile',
    display_name: '延迟期间第一次设置',
    school_name: '合成园所',
  })
  await waitUntil(() => reloads.length === 1, 'first apply requested a context reload')
  await first
  assert.equal(context.config_version, 2)
  assert.equal(state.awaitingContextVersion.value, 2)
  state.className.value = '延迟期间第二次设置'
  await vue.nextTick()
  await state.confirmChange({
    kind: 'current_class',
    name: '延迟期间第二次设置',
    grade: 'middle',
    header_teacher_names: [],
    caregiver_name: null,
  })
  assert.equal(previews.length, 1, 'no second preview may post the known-old version')
  assert.equal(applies.length, 1)
  assert.notEqual(state.queuedConfirm.value, null)
  assert.match(state.errorText.value, /正在等最新配置读取完成/)
  reloads[0].resolve(context)
  await settle()
  await waitUntil(() => previews.length === 2 && applies.length === 2, 'queued confirm ran after the re-read')
  assert.equal(previews[1].expected_config_version, 2)
  assert.equal(previews[1].change.kind, 'current_class')
  assert.equal(applies[1].expected_config_version, 2)
  assert.equal(state.queuedConfirm.value, null)
  // The second apply starts its own reload request; resolve that re-read too.
  await waitUntil(() => reloads.length === 2, 'second apply requested its own reload')
  reloads[1].resolve(context)
  await settle()
  assert.equal(state.awaitingContextVersion.value, null)
  ok('#3 a second ordinary confirm waits for the committed context and posts v2')
}

// ---------------------------------------------------------------------------
async function testFailedContextRereadKeepsQueuedDraft() {
  const context = vue.reactive(contextFixture())
  const previews = []
  const applies = []
  const { state, reloads } = await mountSettingsWithReload({
    context,
    postImpl: async (path, body) => {
      if (path.endsWith('/preview')) {
        previews.push(body)
        return previewPayload(body.change, { expected_config_version: body.expected_config_version })
      }
      applies.push(body)
      context.config_version += 1
      context.profile.display_name = body.change.display_name
      context.school_name = body.change.school_name
      return {
        status: 'applied',
        request_id: body.request_id,
        config_version: context.config_version,
        changed: true,
        affected_plan_ids: [],
        calendar_revision_id: null,
      }
    },
  })
  state.profileName.value = '首次设置'
  state.schoolName.value = '合成园所'
  await vue.nextTick()
  const first = state.confirmChange({
    kind: 'profile',
    display_name: '首次设置',
    school_name: '合成园所',
  })
  await waitUntil(() => reloads.length === 1, 'first apply asked for the context')
  await first
  state.className.value = '读取失败期间的班级草稿'
  await vue.nextTick()
  await state.confirmChange({
    kind: 'current_class',
    name: '读取失败期间的班级草稿',
    grade: 'middle',
    header_teacher_names: [],
    caregiver_name: null,
  })
  const before = applies.length
  reloads[0].reject(new Error('read failed'))
  await settle()
  assert.equal(state.contextReloadFailed.value, true)
  assert.equal(applies.length, before, 'a failed read must not submit the queued change')
  assert.equal(state.className.value, '读取失败期间的班级草稿')
  assert.equal(state.queuedConfirm.value !== null, true)
  // Manual recovery: a successful read of v2 then completes the queued click.
  state.retryContextRead()
  await waitUntil(() => reloads.length === 2, 'manual re-read started')
  reloads[1].resolve(context)
  await settle()
  await waitUntil(() => applies.length === before + 1, 'queued change applies after manual re-read')
  assert.equal(applies.at(-1).expected_config_version, 2)
  assert.equal(state.className.value, '读取失败期间的班级草稿')
  ok('#3 a failed context re-read keeps the queued change and drafts; manual re-read completes it')
}

// ---------------------------------------------------------------------------
// ---------------------------------------------------------------------------
async function testHigherVersionReloadRequiresFreshConfirm() {
  const context = vue.reactive(contextFixture())
  const previews = []
  const applies = []
  const { state, reloads } = await mountSettingsWithReload({
    context,
    postImpl: async (path, body) => {
      if (path.endsWith('/preview')) {
        previews.push(body)
        return previewPayload(body.change, { expected_config_version: body.expected_config_version })
      }
      applies.push(body)
      context.config_version += 1
      return {
        status: 'applied',
        request_id: body.request_id,
        config_version: context.config_version,
        changed: true,
        affected_plan_ids: [],
        calendar_revision_id: null,
      }
    },
  })
  state.profileName.value = '第一次'
  await vue.nextTick()
  const first = state.confirmChange({ kind: 'profile', display_name: '第一次', school_name: '示范幼儿园' })
  await waitUntil(() => reloads.length === 1, 'first reload requested')
  await first
  state.className.value = '待确认班级'
  await vue.nextTick()
  await state.confirmChange({ kind: 'current_class', name: '待确认班级', grade: 'middle', header_teacher_names: [], caregiver_name: null })
  assert.equal(applies.length, 1)
  // A different legitimate commit (class games) reached v3 while the read was pending.
  Object.assign(context, contextFixture({ config_version: 3 }))
  reloads[0].resolve(context)
  await settle()
  assert.equal(applies.length, 1, 'a newer snapshot must not auto-apply the queued change')
  assert.equal(previews.length, 1)
  assert.match(state.errorText.value, /请基于最新配置再次确认/)
  assert.equal(state.className.value, '待确认班级')
  assert.equal(state.awaitingContextVersion.value, null)
  // The next explicit click must preview against the visible v3 snapshot.
  await state.confirmChange({ kind: 'current_class', name: '待确认班级', grade: 'middle', header_teacher_names: [], caregiver_name: null })
  await settle()
  assert.equal(previews.length, 2)
  assert.equal(previews[1].expected_config_version, 3)
  assert.equal(applies.at(-1).expected_config_version, 3)
  assert.equal(context.config_version, 4)
  ok('#3 a higher-version re-read releases the gate; the next click previews/applies at v3')
}
async function testOlderLateReadNeverClearsGate() {
  const context = vue.reactive(contextFixture())
  const previews = []
  const { state, reloads } = await mountSettingsWithReload({
    context,
    postImpl: async (path, body) => {
      if (path.endsWith('/preview')) {
        previews.push(body)
        return previewPayload(body.change, { expected_config_version: body.expected_config_version })
      }
      context.config_version += 1
      return {
        status: 'applied',
        request_id: body.request_id,
        config_version: context.config_version,
        changed: true,
        affected_plan_ids: [],
        calendar_revision_id: null,
      }
    },
  })
  state.profileName.value = '第一次'
  await vue.nextTick()
  const first = state.confirmChange({ kind: 'profile', display_name: '第一次', school_name: '示范幼儿园' })
  await waitUntil(() => reloads.length === 1, 'first reload requested')
  await first
  state.className.value = '旧读取期间的班级草稿'
  await vue.nextTick()
  await state.confirmChange({ kind: 'current_class', name: '旧读取期间的班级草稿', grade: 'middle', header_teacher_names: [], caregiver_name: null })
  // A late response for the previous version must not consume the gate.
  reloads[0].resolve(contextFixture({ config_version: 1 }))
  await settle()
  assert.equal(state.awaitingContextVersion.value, 2)
  assert.equal(state.queuedConfirm.value !== null, true)
  assert.equal(previews.length, 1)
  ok('#3 an older late read never clears the committed-version gate or loses the queued draft')
}
async function testCollaborationStateSpecificFocusRoutes() {
  const focused = []
  const scrolled = []
  const queried = []
  const target = {
    parentElement: null,
    scrollIntoView: (options) => scrolled.push(options),
    hasAttribute: () => true,
    focus: () => focused.push('target'),
  }
  const root = { parentElement: null }
  const documentStub = {
    querySelector: (selector) => {
      queried.push(selector)
      if (selector === '[data-d1="collaboration"]') return root
      if (selector === '[data-d1="collaboration-class-unknown"]') return null
      return target
    },
  }
  const { state } = await mountSettings({ document: documentStub })
  const sections = []
  let scenario = 'promotion'
  state.collaborationPanelRef.value = {
    pendingWrite: () => null,
    pendingPromotion: () => null,
    promotionStale: () => scenario === 'promotion',
    currentStatus: () => ({
      connected: true,
      teacher: { teacher_id: 't1', school_id: 's1' },
    }),
    currentPreview: () => (scenario === 'preview' ? { source_teacher_name: '合成老师' } : null),
    currentPublishPreview: () => (scenario === 'publish' ? { classLabel: '合成中班' } : null),
    focusDirectory: (section) => sections.push(section),
  }

  await state.focusTarget({ kind: 'online-collaboration' })
  assert.equal(state.activeSection.value, 'collaboration')
  assert.equal(sections.at(-1), 'promotion')
  assert.ok(queried.includes('[data-d1="collaboration-promotion-form"]'))
  assert.equal(focused.length, 1)
  assert.equal(scrolled.at(-1)?.block, 'center')

  scenario = 'preview'
  queried.length = 0
  focused.length = 0
  await state.focusTarget({ kind: 'online-collaboration' })
  assert.equal(sections.at(-1), 'game-config')
  assert.ok(queried.includes('[data-d1="collaboration-preview"]'))

  scenario = 'publish'
  queried.length = 0
  focused.length = 0
  await state.focusTarget({ kind: 'online-collaboration' })
  assert.equal(sections.at(-1), 'game-config')
  assert.ok(queried.includes('[data-d1="collaboration-publish-preview"]'))
  assert.equal(focused.length, 1)
  ok('collaboration focus selects promotion/config pages and targets stale/import/publish content')
}

async function testAiDraftTargetsCoverBusyAndPendingWrites() {
  const harness = new Harness({
    overrides: {
      '../client': { apiGet: async () => null, apiPatch: async () => null, apiPost: async () => null, ApiError, pathSegment: (v) => v },
      '../operations': { queryAiReceipt: async () => ({ state: 'missing' }), receiptMessage: () => '', isIndeterminate: () => false },
    },
  })
  const { state } = harness.setup('views/AiSettingsPanel.vue', {})
  state.busy.value = 'clear'
  assert.equal(state.draftTargets().join(','), 'ai-config')
  state.busy.value = 'adapt-daily_lesson_split'
  assert.equal(state.draftTargets().join(','), 'ai-prompts')
  state.busy.value = 'default-other_activities_generate'
  assert.equal(state.draftTargets().join(','), 'ai-prompts')
  state.busy.value = ''
  state.pendingWrites.value = [{ key: 'clear', label: '清除密钥', method: 'POST', path: '/x', body: { request_id: 'r1' }, kind: 'clear' }]
  assert.equal(state.draftTargets().join(','), 'ai-config')
  state.pendingWrites.value = [{ key: 'adapt-daily_lesson_split', label: '适配', method: 'POST', path: '/x', body: { request_id: 'r2' }, kind: 'adapt' }]
  assert.equal(state.draftTargets().join(','), 'ai-prompts')
  harness.unmount()
  ok('#11 AI busy and unresolved writes project onto their own settings region')
}

async function testSettingsTargetsPerTermAndNoWrite() {
  const context = vue.reactive(contextFixture({
    terms: [
      { id: 't1', name: '第一学期', start_date: '2026-09-01', end_date: '2026-09-30', current_calendar_revision_id: 'r1' },
      { id: 't2', name: '第二学期', start_date: '2026-10-01', end_date: '2027-01-31', current_calendar_revision_id: 'r2' },
      { id: 't3', name: '第三学期', start_date: '2027-02-01', end_date: '2027-06-30', current_calendar_revision_id: 'r3' },
    ],
  }))
  const { state, posts } = await mountSettings({
    context,
    postImpl: async () => {
      throw new Error('leave diagnostics must not write')
    },
  })
  state.profileName.value = '待处理姓名'
  state.className.value = '待处理班级'
  state.termForms.value[1].name = '改过的第二学期'
  state.termForms.value[2].name = '改过的第三学期'
  await settle()
  const targets = state.draftTargets()
  assert.equal(
    targets
      .filter((target) => target.kind === 'term')
      .map((target) => `${target.kind}:${target.id}`)
      .join(','),
    'term:t2,term:t3',
    'each edited term is a distinct stable target',
  )
  assert.ok(targets.some((target) => target.kind === 'profile'))
  assert.ok(targets.some((target) => target.kind === 'class'))
  assert.equal(posts.length, 0, 'listing targets must not write')
  ok('#11 settings targets list every dirty term by id and never write')
}

async function testSettingsGroupsStartCollapsedAndFocusExpandsAncestors() {
  const { state, emitted } = await mountSettings()
  assert.deepEqual(
    { ...state.expandedGroups },
    { backup: false, terms: false, calendar: false, games: false },
  )
  state.newTermName.value = '新学期草稿'
  state.overrideDate.value = '2026-09-20'
  await settle()
  await state.focusTarget({ kind: 'new-term' })
  assert.equal(state.expandedGroups.terms, true)
  await state.focusTarget({ kind: 'override' })
  assert.equal(state.expandedGroups.calendar, true)
  await state.focusTarget({ kind: 'ai-config' })
  assert.equal('ai' in state.expandedGroups, false)
  await state.focusTarget({ kind: 'game-config' })
  assert.equal(state.expandedGroups.games, true)
  await state.focusTarget({ kind: 'online-collaboration' })
  assert.equal(state.activeSection.value, 'collaboration')
  assert.ok(
    emitted.some((event) => event[0] === 'section' && event[1] === 'collaboration'),
  )
  state.openMainSection()
  assert.equal(state.activeSection.value, 'main')
  assert.ok(emitted.some((event) => event[0] === 'section' && event[1] === null))
  ok('settings: purpose groups start collapsed and target focus opens the containing groups')
}

async function testCollaborationPendingFocusSelectsRedeemOrReceipt() {
  const { state } = await mountSettings()
  assert.equal(
    state.collaborationFocusSelector(true, false, false),
    '[data-d1="collaboration-redeem-code"]',
  )
  assert.equal(
    state.collaborationFocusSelector(false, true, false),
    '[data-d1="collaboration-redeem-code"]',
  )
  assert.equal(
    state.collaborationFocusSelector(true, false, true),
    '[data-d1="collaboration-pending-actions"] button',
  )
  assert.equal(
    state.collaborationFocusSelector(false, true, true),
    '[data-d1="collaboration-query-promotion"]',
  )
  assert.equal(state.collaborationFocusSelector(false, false, true), null)
  const source = fs.readFileSync(
    path.join(d1Dir, 'views/SettingsView.vue'),
    'utf8',
  )
  assert.match(source, /输入管理员发的一次性码，连接后选择班级。/)
  assert.doesNotMatch(source, /连接、发码、选班和写入均由下方明确操作发起/)
  ok('settings: disconnected pending focus uses the one-time code input, not manual credentials')
}

// App.vue + real SettingsView: R17 settings-draft close protection (§16.3)
// ---------------------------------------------------------------------------
// ---------------------------------------------------------------------------

async function mountAppWithRealSettings({ hostCalls, postImpl } = {}) {
  const app = await mountApp({ hostCalls })
  app.state.view.value = { name: 'settings' }
  const settings = await mountSettings({
    postImpl:
      postImpl ??
      (async () => {
        throw new Error('unexpected configuration POST')
      }),
  })
  // Deliver the actual SettingsView draft-active emissions to the App
  // handler, equivalent to the real template binding
  // ``@draft-active="(active) => settingsDraftActive = active"``. The draft
  // state itself comes from the real component model, never a boolean stub.
  const emittedPush = settings.emitted.push.bind(settings.emitted)
  settings.emitted.push = (...items) => {
    for (const event of items) {
      if (event[0] === 'draft-active') {
        app.state.settingsDraftActive.value = event[1]
      }
      if (event[0] === 'draft-targets') {
        app.state.settingsDraftTargets.value = event[1]
      }
    }
    return emittedPush(...items)
  }
  // Mirror the real App template binding: the settings ``frozen`` prop
  // follows the close freeze.
  vue.watch(
    app.state.closeLocked,
    (value) => {
      settings.props.frozen = value
    },
    { flush: 'sync' },
  )
  return { app, settings }
}

async function testBackupEntryAndCloseRecheckOfferSameTargets() {
  const host = hostApi()
  host.closeHost.begin('C1')
  const { app, settings } = await mountAppWithRealSettings({
    hostCalls: host,
    postImpl: async () => {
      throw new Error('no write expected')
    },
  })
  settings.state.profileName.value = '待处理姓名'
  await settle()
  app.state.openMaintenance()
  assert.equal(app.state.maintenanceOpen.value, false)
  assert.ok(app.state.blockedDraftNotice.value, 'backup entry keeps the structured notice')
  assert.equal(app.state.blockedDraftNotice.value.kind, 'settings')
  assert.equal(
    app.state.blockedDraftNotice.value.targets.map((target) => target.kind).join(','),
    'profile',
  )
  settings.state.className.value = '待处理班级'
  await settle()
  app.state.blockedDraftNotice.value = null
  const close = app.state.onRequestClose('C1')
  await settle()
  await waitUntil(
    () => app.state.blockedDraftNotice.value !== null,
    'close recheck publishes targets',
  )
  host.closeHost.end('C1', 'canceled')
  app.state.resolveCloseTaskChoice('keep_waiting')
  await close
  assert.ok(app.state.blockedDraftNotice.value)
  assert.equal(
    app.state.blockedDraftNotice.value.targets.map((target) => target.kind).join(','),
    'profile,class',
  )
  assert.equal(settings.state.profileName.value, '待处理姓名')
  assert.equal(settings.state.className.value, '待处理班级')
  ok('#11 backup entry and close recheck publish the same structured targets')
}

async function testNoticeFollowsRemainingTargetsAfterPartialApply() {
  const context = contextFixture()
  const { app, settings } = await mountAppWithRealSettings({
    postImpl: async (path, body) => {
      if (path.endsWith('/preview')) return previewFor(body)
      if (path.endsWith('/apply')) return appliedFor(body, 2)
      throw new Error('unexpected path ' + path)
    },
  })
  app.state.settingsDraftTargets.value = [
    { kind: 'profile' },
    { kind: 'class' },
  ]
  app.state.settingsDraftActive.value = true
  app.state.notifyBlockedDraft({
    kind: 'settings',
    message: '设置修改尚未确认',
    targets: [{ kind: 'profile' }, { kind: 'class' }],
  })
  await settle()
  app.state.settingsDraftTargets.value = [{ kind: 'class' }]
  await settle()
  const notice = app.state.blockedDraftNotice.value
  assert.ok(notice, 'the notice stays while one target remains')
  assert.equal(
    notice.targets.map((target) => target.kind).join(','),
    'class',
    'the resolved profile target disappears',
  )
  app.state.settingsDraftTargets.value = []
  await settle()
  assert.equal(app.state.blockedDraftNotice.value, null, 'the last resolved target clears the notice')
  ok('#11 notice follows the remaining structured targets')
}

async function testSettingsLeaveOffersPerTargetNotice() {
  const posts = []
  const { app, settings } = await mountAppWithRealSettings({
    postImpl: async (path, body) => {
      posts.push({ path, body })
      throw new Error('no write expected')
    },
  })
  settings.state.profileName.value = '待处理姓名'
  settings.state.className.value = '待处理班级'
  settings.state.termForms.value[0].name = '待处理学期'
  await settle()
  const outcome = await app.state.leaveForAction('settings', () => 'left')
  assert.equal(outcome, 'stayed')
  const notice = app.state.blockedDraftNotice.value
  assert.ok(notice, 'the shell keeps the structured blocking notice')
  assert.equal(notice.kind, 'settings')
  assert.equal(
    (notice.targets ?? []).map((target) => `${target.kind}:${target.id ?? ''}`).join(','),
    'profile:,class:,term:t1',
  )
  assert.equal(posts.length, 0, 'the notice must not write')
  assert.equal(app.state.view.value.name, 'settings', 'the page stays mounted')
  assert.equal(settings.state.profileName.value, '待处理姓名')
  assert.equal(settings.state.className.value, '待处理班级')
  assert.equal(settings.state.termForms.value[0].name, '待处理学期')
  assert.equal(settings.state.expandedGroups.terms, false)
  await settings.state.focusTarget({ kind: 'term', id: 't1' })
  assert.equal(
    settings.state.expandedGroups.terms,
    true,
    'the notice target opens its collapsed term group',
  )
  app.state.goToBlockedTarget(notice.targets[0])
  ok('#11 leave keeps the page, lists every target and warns without writing')
}

async function testCloseSettingsDraftDuringWaitStaysAndKeepsDraft() {
  // Review §16.3: the settings page has no draft when B starts and passes
  // the initial settings check; while B waits in the final confirmation gate
  // the user types a real profile-name draft (actual SettingsView model ->
  // draft-active emit -> shell). The final decision must re-check it: no
  // allow leaves, the settings keep every input and the pending request is
  // released (explicit deny). After the user explicitly cancels the draft
  // through the real flow, the next close proceeds normally.
  const heldStaleQuery = deferred()
  const host = hostApi()
  host.closeHost.begin('A')
  host.closeHost.end('A', 'canceled')
  host.closeHost.begin('B')
  const realQuery = host.api.get_close_state
  host.api.get_close_state = async (payload) => {
    const answer = await realQuery(payload)
    if (payload.close_request_id === 'A') await heldStaleQuery.promise
    return answer
  }
  const { app, settings } = await mountAppWithRealSettings({ hostCalls: host })
  await settle()
  const stale = app.state.onRequestClose('A', 1)
  const current = app.state.onRequestClose('B', 2)
  await waitUntil(
    () => app.state.coordinator.isBusy() && app.state.openCloseIds.has('B'),
    'B in the close gate',
  )
  await new Promise((resolve) => setTimeout(resolve, 40))
  assert.equal(app.state.closeLocked.value, false)
  assert.equal(settings.props.frozen, false)
  assert.equal(settings.state.draftActive.value, false)
  assert.equal(closeCallsFor(host, 'B').length, 0)
  // Real settings model input while B waits.
  settings.state.profileName.value = '等待关闭期间新修改的姓名'
  await settle()
  assert.equal(
    app.state.isSettingsDraftBlocking(),
    true,
    'the actual draft-active emit must reach the shell',
  )
  heldStaleQuery.resolve()
  await Promise.all([stale, current])
  const bCalls = closeCallsFor(host, 'B')
  assert.equal(bCalls.length, 1, 'B answers the pending request exactly once')
  assert.equal(
    bCalls[0].payload.allow,
    false,
    'an unconfirmed settings draft created during the wait must not allow the close',
  )
  assert.equal(app.state.closeFinalAllowed.value, false)
  assert.equal(app.state.closeLocked.value, false)
  assert.equal(settings.state.profileName.value, '等待关闭期间新修改的姓名')
  assert.equal(settings.state.draftActive.value, true)
  assert.equal(host.closeHost.state, 'canceled')
  assert.equal(
    settings.posts.length,
    0,
    'the draft must never be applied or posted by the close',
  )
  // Explicit cancel through the real SettingsView flow; the next close
  // proceeds normally (initial clean settings page).
  settings.state.cancelDraft()
  await settle()
  assert.equal(settings.state.draftActive.value, false)
  assert.equal(app.state.settingsDraftActive.value, false)
  host.closeHost.begin('C')
  await app.state.onRequestClose('C')
  const cCalls = closeCallsFor(host, 'C')
  assert.equal(cCalls.length, 1)
  assert.equal(cCalls[0].payload.allow, true)
  assert.equal(app.state.closeFinalAllowed.value, true)
  ok('close gate: a settings draft during the final wait stays; explicit cancel then close works (R17 §16.3)')
}

async function testCloseSettingsPreviewDuringWaitStays() {
  // "仍在预览／应用流程": a real preview opened during the wait is part of
  // the draft state; the final check keeps the page instead of allowing the
  // close with an open/unapplied preview.
  const heldStaleQuery = deferred()
  const host = hostApi()
  host.closeHost.begin('A')
  host.closeHost.end('A', 'canceled')
  host.closeHost.begin('B')
  const realQuery = host.api.get_close_state
  host.api.get_close_state = async (payload) => {
    const answer = await realQuery(payload)
    if (payload.close_request_id === 'A') await heldStaleQuery.promise
    return answer
  }
  const { app, settings } = await mountAppWithRealSettings({
    hostCalls: host,
    postImpl: async (path) => {
      if (path.endsWith('/preview')) {
        return {
          expected_config_version: 1,
          normalized_change: {
            kind: 'profile',
            display_name: '预览中的姓名',
            school_name: '示范幼儿园',
          },
          changed: true,
          preview_token: 'token-wait',
          expires_at: 'x',
          before: null,
          after: null,
          calendar_diff: [],
          impact: { retained_header_count: 1, affected_plans: [], counts: {} },
        }
      }
      throw new Error(`unexpected POST ${path}`)
    },
  })
  await settle()
  const stale = app.state.onRequestClose('A', 1)
  const current = app.state.onRequestClose('B', 2)
  await waitUntil(
    () => app.state.coordinator.isBusy() && app.state.openCloseIds.has('B'),
    'B in the close gate',
  )
  // The user opens a real preview while B waits (preview request + response).
  settings.state.profileName.value = '预览中的姓名'
  await settle()
  await settings.state.previewChange({
    kind: 'profile',
    display_name: '预览中的姓名',
    school_name: '示范幼儿园',
  })
  await settle()
  assert.equal(settings.state.previewData.value !== null, true)
  assert.equal(app.state.isSettingsDraftBlocking(), true)
  heldStaleQuery.resolve()
  await Promise.all([stale, current])
  const bCalls = closeCallsFor(host, 'B')
  assert.equal(bCalls.length, 1)
  assert.equal(
    bCalls[0].payload.allow,
    false,
    'an open settings preview must not allow the close',
  )
  assert.equal(app.state.closeFinalAllowed.value, false)
  assert.equal(settings.state.previewData.value !== null, true)
  assert.equal(settings.posts.filter((post) => post.path.endsWith('/preview')).length, 1)
  assert.equal(
    settings.posts.filter((post) => post.path.endsWith('/apply')).length,
    0,
    'the close never applies the preview',
  )
  ok('close gate: an open settings preview during the final wait stays (R17 §16.3)')
}

async function testCloseSettingsDraftAfterFailedWaitStays() {
  // "等待失败": the stale verification fails fast (authority queries lost)
  // while B waits; the final check must still see the settings draft typed
  // during that wait.
  const failGate = deferred()
  const host = hostApi()
  host.closeHost.begin('A')
  host.closeHost.end('A', 'canceled')
  host.closeHost.begin('B')
  const realQuery = host.api.get_close_state
  host.api.get_close_state = async (payload) => {
    if (payload.close_request_id === 'A') {
      await failGate.promise
      throw new Error('authority query lost')
    }
    return realQuery(payload)
  }
  const { app, settings } = await mountAppWithRealSettings({ hostCalls: host })
  await settle()
  const stale = app.state.onRequestClose('A', 1)
  const current = app.state.onRequestClose('B', 2)
  await waitUntil(
    () => app.state.coordinator.isBusy() && app.state.openCloseIds.has('B'),
    'B in the close gate',
  )
  settings.state.profileName.value = '失败等待期间新修改的姓名'
  await settle()
  assert.equal(app.state.isSettingsDraftBlocking(), true)
  failGate.resolve()
  await Promise.all([stale, current])
  const bCalls = closeCallsFor(host, 'B')
  assert.equal(bCalls.length, 1)
  assert.equal(
    bCalls[0].payload.allow,
    false,
    'the failed wait must not allow the close over the settings draft',
  )
  assert.equal(app.state.closeFinalAllowed.value, false)
  assert.equal(settings.state.profileName.value, '失败等待期间新修改的姓名')
  assert.equal(settings.state.draftActive.value, true)
  assert.equal(closeCallsFor(host, 'A').length, 0, 'the failed stale A stays silent')
  ok('close gate: a settings draft after a failed wait stays (R17 §16.3)')
}

async function testCloseSettingsDraftDuringWaitAfterReplacementStays() {
  // "请求替代": B is confirmed and waiting, then the host moves to C while A
  // still verifies; C retires B and waits in the same gate. The newest
  // request must re-check the settings draft typed during the wait too.
  const heldStaleQuery = deferred()
  const host = hostApi()
  host.closeHost.begin('A')
  host.closeHost.end('A', 'canceled')
  host.closeHost.begin('B')
  const realQuery = host.api.get_close_state
  host.api.get_close_state = async (payload) => {
    const answer = await realQuery(payload)
    if (payload.close_request_id === 'A') await heldStaleQuery.promise
    return answer
  }
  const { app, settings } = await mountAppWithRealSettings({ hostCalls: host })
  await settle()
  const stale = app.state.onRequestClose('A', 1)
  const currentB = app.state.onRequestClose('B', 2)
  await waitUntil(
    () => app.state.coordinator.isBusy() && app.state.openCloseIds.has('B'),
    'B in the close gate',
  )
  host.closeHost.begin('C')
  const currentC = app.state.onRequestClose('C', 3)
  await waitUntil(() => app.state.abortedCloseIds.has('B'), 'C retired B')
  settings.state.profileName.value = '替代等待期间新修改的姓名'
  await settle()
  assert.equal(app.state.isSettingsDraftBlocking(), true)
  heldStaleQuery.resolve()
  await Promise.all([stale, currentB, currentC])
  assert.equal(closeCallsFor(host, 'A').length, 0, 'the stale A stays silent')
  assert.equal(closeCallsFor(host, 'B').length, 0, 'the replaced B stays silent')
  const cCalls = closeCallsFor(host, 'C')
  assert.equal(cCalls.length, 1)
  assert.equal(
    cCalls[0].payload.allow,
    false,
    'the newest request must not allow over the settings draft',
  )
  assert.equal(app.state.closeFinalAllowed.value, false)
  assert.equal(settings.state.profileName.value, '替代等待期间新修改的姓名')
  assert.equal(settings.state.draftActive.value, true)
  ok('close gate: a settings draft stays after request replacement (R17 §16.3)')
}

async function testCloseSettingsDraftDuringWaitTimeoutStays() {
  // "超时": the bounded verification gate expires with stale verifications
  // still in flight; the final re-check must still see the settings draft
  // created during that wait (same final-check path as the timeout branch
  // proven for the editor).
  const held = deferred()
  const host = hostApi()
  host.closeHost.begin('B')
  const realQuery = host.api.get_close_state
  host.api.get_close_state = async (payload) => {
    if (String(payload.close_request_id).startsWith('A')) await held.promise
    return realQuery(payload)
  }
  const { app, settings } = await mountAppWithRealSettings({ hostCalls: host })
  const started = Date.now()
  const stale = [app.state.onRequestClose('A1')]
  await waitUntil(() => app.state.verifyingCloseIds.has('A1'), 'A1 verifying')
  const current = app.state.onRequestClose('B')
  await waitUntil(
    () => app.state.coordinator.isBusy() && app.state.openCloseIds.has('B'),
    'B in the close gate',
  )
  while (Date.now() - started < 3000) {
    await new Promise((resolve) => setTimeout(resolve, 50))
  }
  stale.push(app.state.onRequestClose('A2'))
  while (Date.now() - started < 6500) {
    await new Promise((resolve) => setTimeout(resolve, 50))
  }
  stale.push(app.state.onRequestClose('A3'))
  while (Date.now() - started < 8500) {
    await new Promise((resolve) => setTimeout(resolve, 50))
  }
  settings.state.className.value = '超时等待期间新修改的班级'
  await settle()
  assert.equal(app.state.isSettingsDraftBlocking(), true)
  while (
    closeCallsFor(host, 'B').length === 0 &&
    Date.now() - started < 30000
  ) {
    await new Promise((resolve) => setTimeout(resolve, 100))
  }
  const elapsed = Date.now() - started
  const bCalls = closeCallsFor(host, 'B')
  assert.ok(elapsed >= 10000, `B waited for the bounded gate (${elapsed}ms)`)
  assert.equal(bCalls.length, 1)
  assert.equal(
    bCalls[0].payload.allow,
    false,
    'the timeout must not allow the close over the settings draft',
  )
  held.resolve()
  await Promise.all([...stale, current])
  await settle()
  assert.equal(app.state.closeFinalAllowed.value, false)
  assert.equal(settings.state.className.value, '超时等待期间新修改的班级')
  for (const id of ['A1', 'A2', 'A3']) {
    assert.equal(closeCallsFor(host, id).length, 0, `${id} stays silent`)
  }
  ok('close gate: a settings draft survives the bounded wait timeout (R17 §16.3)')
}

// ---------------------------------------------------------------------------
// ExportDialog.vue: generation vs native lifecycle (R6)
// ---------------------------------------------------------------------------

function exportResponse(bytes = [1, 2, 3]) {
  return {
    ok: true,
    status: 200,
    blob: async () => ({
      arrayBuffer: async () => new Uint8Array(bytes).buffer,
      size: bytes.length,
    }),
    headers: {
      get: (name) => {
        if (name.toLowerCase() === 'content-disposition') {
          return "attachment; filename*=UTF-8''%E6%97%A5%E8%AE%A1%E5%88%92.docx"
        }
        return null
      },
    },
  }
}

async function mountExport({ fetchImpl, saveDocx, saveResult } = {}) {
  const host = hostApi({ saveDocx, saveResult })
  const harness = new Harness({
    overrides: {
      '../client': {
        ApiError,
        sessionHeaders: () => ({}),
      },
    },
    fetchImpl,
  })
  harness.window.pywebview = { api: host.api }
  const { state, emitted, props } = harness.setup('views/ExportDialog.vue', {
    open: true,
    planDate: '2026-09-15',
    planId: 'p1',
    disabled: false,
  })
  return { harness, host, state, emitted, props }
}

function busyEvents(emitted) {
  return emitted
    .filter((event) => event[0] === 'busy')
    .map((event) => event[1])
}

async function testExportPendingKeepsMutexUntilExplicitReconciliation() {
  let fetchCalls = 0
  const saveCalls = []
  const { harness, host, state, emitted } = await mountExport({
    fetchImpl: async () => {
      fetchCalls += 1
      return exportResponse()
    },
    saveDocx: async () => ({ status: 'pending' }),
  })
  await state.runExport()
  assert.equal(fetchCalls, 1)
  assert.equal(state.phase.value, 'save_result_unknown')
  assert.equal(
    busyEvents(emitted).at(-1),
    true,
    'pending keeps the export mutex/busy signal',
  )

  // No second write and no close while the result is unresolved.
  await state.runExport()
  assert.equal(fetchCalls, 1, 'unresolved native save never starts a new export')
  state.retryFromScratch()
  await settle()
  assert.equal(fetchCalls, 1, 'retry refused while the mutex is held')
  state.close()
  assert.equal(
    emitted.filter((event) => event[0] === 'update:open').length,
    0,
    'dialog close refused while the mutex is held',
  )

  // The read-only query can resolve the operation.
  host.api.get_save_result = async () => ({
    status: 'saved',
    filename: '已保存.docx',
    bytes: 3,
  })
  await state.queryLastResult()
  assert.equal(state.phase.value, 'saved')
  assert.equal(busyEvents(emitted).at(-1), false)
  // The query recovery path reaches the same single saved entry: one toast
  // and one automatic close, with no second write or close request.
  assert.equal(
    emitted.filter((event) => event[0] === 'update:open').length,
    1,
    'saved query closes the current export dialog exactly once',
  )
  assert.equal(
    harness.messages.filter((message) => message === '文件已保存').length,
    1,
    'saved query shows exactly one saved toast',
  )
  ok('export: pending keeps busy, refuses re-export/close, query resolves it and closes once')
}

async function testExportUnknownRequiresExplicitFileCheck() {
  let fetchCalls = 0
  const saveRequestIds = []
  const { state, emitted } = await mountExport({
    fetchImpl: async () => {
      fetchCalls += 1
      return exportResponse()
    },
    saveDocx: async (payload) => {
      saveRequestIds.push(payload.request_id)
      return { status: 'unknown' }
    },
  })
  await state.runExport()
  assert.equal(state.phase.value, 'save_result_unknown')
  assert.equal(state.unresolvedKind.value, 'unknown')
  assert.equal(busyEvents(emitted).at(-1), true)

  // New operations stay refused until the user explicitly reconciled the
  // target file.
  state.retryFromScratch()
  await settle()
  assert.equal(fetchCalls, 1)
  state.confirmFileChecked()
  await settle()
  assert.equal(busyEvents(emitted).at(-1), false)
  state.retryFromScratch()
  await waitUntil(() => saveRequestIds.length === 2, 'second save operation')
  assert.equal(fetchCalls, 2)
  assert.equal(saveRequestIds.length, 2)
  assert.notEqual(saveRequestIds[0], saveRequestIds[1], 'new operation id')
  ok('export: unknown holds the mutex until an explicit file check')
}

async function testExportPendingOnlyAllowsReadOnlyQueries() {
  let fetchCalls = 0
  let saveCalls = 0
  const { harness, host, state, emitted } = await mountExport({
    fetchImpl: async () => {
      fetchCalls += 1
      return exportResponse()
    },
    saveDocx: async () => {
      saveCalls += 1
      return { status: 'pending' }
    },
    saveResult: async () => ({ status: 'pending' }),
  })
  await state.runExport()
  assert.equal(state.phase.value, 'save_result_unknown')
  assert.equal(state.unresolvedKind.value, 'pending')
  assert.equal(busyEvents(emitted).at(-1), true)

  // An explicitly pending operation must not be unlockable by checking the
  // target file: only the read-only query path is available.
  state.confirmFileChecked()
  assert.equal(state.nativeBusy.value, true)
  assert.equal(state.unresolvedKind.value, 'pending')
  assert.equal(busyEvents(emitted).at(-1), true)

  // No second export, no second native write, no close.
  await state.runExport()
  state.retryFromScratch()
  await settle()
  assert.equal(fetchCalls, 1)
  assert.equal(saveCalls, 1)
  state.close()
  assert.equal(
    emitted.filter((event) => event[0] === 'update:open').length,
    0,
  )

  // A query that still answers pending keeps exactly the original operation.
  await state.queryLastResult()
  assert.equal(state.unresolvedKind.value, 'pending')
  assert.equal(state.nativeBusy.value, true)
  assert.equal(saveCalls, 1)

  // The terminal answer arrives through the read-only path and releases the
  // mutex.
  host.api.get_save_result = async () => ({
    status: 'saved',
    filename: 'x.docx',
    bytes: 3,
  })
  await state.queryLastResult()
  assert.equal(state.phase.value, 'saved')
  assert.equal(state.unresolvedKind.value, null)
  await settle()
  assert.equal(busyEvents(emitted).at(-1), false)
  assert.equal(
    emitted.filter((event) => event[0] === 'update:open').length,
    1,
    'the terminal query closes the dialog once',
  )
  assert.equal(
    harness.messages.filter((message) => message === '文件已保存').length,
    1,
  )
  ok('export: pending allows read-only queries only, never the file-check unlock')
}

async function testExportUnconfirmedOnlyRequeries() {
  let saveCalls = 0
  const { host, state, emitted } = await mountExport({
    fetchImpl: async () => exportResponse(),
    saveDocx: async () => {
      saveCalls += 1
      if (saveCalls === 1) throw new Error('bridge lost')
      return { status: 'saved', filename: 'x.docx', bytes: 3 }
    },
    saveResult: async () => {
      throw new Error('query lost')
    },
  })
  await state.runExport()
  assert.equal(state.unresolvedKind.value, 'unconfirmed')
  assert.equal(state.nativeBusy.value, true)
  // A communication failure is never an explicit unknown: the file-check
  // unlock stays unavailable.
  state.confirmFileChecked()
  assert.equal(state.nativeBusy.value, true)
  assert.equal(state.unresolvedKind.value, 'unconfirmed')
  // A later query that reports an explicit unknown opens the file-check path.
  host.api.get_save_result = async () => ({ status: 'unknown' })
  await state.queryLastResult()
  assert.equal(state.unresolvedKind.value, 'unknown')
  state.confirmFileChecked()
  assert.equal(state.nativeBusy.value, false)
  await settle()
  assert.equal(busyEvents(emitted).at(-1), false)
  // And a new operation is possible after the file check.
  state.retryFromScratch()
  await waitUntil(() => state.phase.value === 'saved', 'retry after the file check')
  assert.equal(saveCalls, 2)
  ok('export: unconfirmed only requeries; explicit unknown gates the file check')
}

async function testExportScopeChangeDuringGenerationRestoresControls() {
  const pendingFetch = deferred()
  let fetchCalls = 0
  const saveCalls = []
  const { host, state, emitted } = await mountExport({
    fetchImpl: async () => {
      fetchCalls += 1
      return pendingFetch.promise
    },
    saveDocx: async (payload) => {
      saveCalls.push(payload)
      return { status: 'saved', filename: 'x.docx', bytes: 3 }
    },
  })
  const running = state.runExport()
  await settle()
  assert.equal(state.generating.value, true)

  // Change the range while the generation is in flight.
  state.setMode('month')
  await vue.nextTick()
  assert.equal(state.generating.value, false, 'generation safely invalidated')
  assert.equal(busyEvents(emitted).at(-1), false)

  pendingFetch.resolve(exportResponse())
  await running
  assert.equal(saveCalls.length, 0, 'stale response must not open a dialog')
  assert.equal(state.phase.value, 'idle')
  ok('export: a scope change during generation invalidates it and restores controls')
}

async function testExportLostBridgeReplyKeepsMutex() {
  const { state, emitted } = await mountExport({
    fetchImpl: async () => exportResponse(),
    saveDocx: async () => {
      throw new Error('bridge response lost')
    },
    saveResult: async () => ({ status: 'unknown' }),
  })
  await state.runExport()
  assert.equal(state.phase.value, 'save_result_unknown')
  assert.equal(busyEvents(emitted).at(-1), true)
  ok('export: a lost bridge reply resolves to unknown and keeps the mutex')
}

async function testExportNormalRequestHasNoAckAndReachesHostOnce() {
  let fetchCalls = 0
  let exportBody = null
  const saveCalls = []
  const { harness, state, emitted } = await mountExport({
    fetchImpl: async (_url, options) => {
      fetchCalls += 1
      exportBody = JSON.parse(options.body)
      return exportResponse()
    },
    saveDocx: async (payload) => {
      saveCalls.push(payload)
      return { status: 'saved', filename: '正常导出.docx', bytes: 3 }
    },
  })
  state.setMode('day')
  await vue.nextTick()
  await state.runExport()
  assert.equal(fetchCalls, 1, 'normal missing-content style export is one request')
  assert.deepEqual(exportBody, {
    from: '2026-09-15',
    to: '2026-09-15',
  })
  assert.equal(saveCalls.length, 1, 'one request reaches one host save')
  assert.equal(state.phase.value, 'saved')
  assert.equal(
    emitted.filter((event) => event[0] === 'update:open').length,
    1,
  )
  assert.equal(
    harness.messages.filter((message) => message === '文件已保存').length,
    1,
  )
  const source = fs.readFileSync(
    path.join(d1Dir, 'views/ExportDialog.vue'),
    'utf8',
  )
  assert.equal(source.includes('export-ack'), false)
  assert.equal(source.includes('ack_missing'), false)
  assert.equal(source.includes('expected_context'), false)
  ok('export: normal request has no separate missing ack and reaches the host once')
}

async function testExportTerminalResultsReleaseMutex() {
  for (const [status, phase] of [
    ['saved', 'saved'],
    ['canceled', 'canceled'],
    [
      'failed',
      'save_failed',
    ],
  ]) {
    const { harness, state, emitted } = await mountExport({
      fetchImpl: async () => exportResponse(),
      saveDocx: async () => ({ status, message: '注入失败' }),
    })
    await state.runExport()
    assert.equal(state.phase.value, phase, status)
    assert.equal(busyEvents(emitted).at(-1), false, status)
    assert.equal(
      emitted.filter((event) => event[0] === 'update:open').length,
      status === 'saved' ? 1 : 0,
      `${status}: only explicit saved closes the dialog`,
    )
    assert.equal(
      harness.messages.filter((message) => message === '文件已保存').length,
      status === 'saved' ? 1 : 0,
      `${status}: only explicit saved shows the saved toast`,
    )
  }
  ok('export: terminal results release the mutex; only saved closes and toasts once')
}

async function testExportLateQueryFromOldOperationNeverTouchesNewPending() {
  // Q1 (delayed) and Q2 answer for operation A; Q2 already reports the
  // terminal saved. The user starts operation B (authoritatively pending);
  // Q1's late saved must never be applied to B (R6).
  let fetchCalls = 0
  const saveIds = []
  const delayedQ1 = deferred()
  let queriesForA = 0
  const { harness, host, state, emitted, props } = await mountExport({
    fetchImpl: async () => {
      fetchCalls += 1
      return exportResponse()
    },
    saveDocx: async (payload) => {
      saveIds.push(payload.request_id)
      return { status: 'pending' }
    },
    saveResult: async (payload) => {
      if (payload.request_id === saveIds[0]) {
        queriesForA += 1
        if (queriesForA === 1) return delayedQ1.promise
        return { status: 'saved', filename: 'A.docx', bytes: 3 }
      }
      return { status: 'pending' }
    },
  })
  await state.runExport()
  assert.equal(state.unresolvedKind.value, 'pending')
  const q1 = state.queryLastResult()
  await state.queryLastResult()
  assert.equal(state.phase.value, 'saved', 'Q2 resolves the old operation')
  assert.equal(state.nativeBusy.value, false)
  assert.equal(
    emitted.filter((event) => event[0] === 'update:open').length,
    1,
    'A saved closes its own dialog once',
  )
  assert.equal(
    harness.messages.filter((message) => message === '文件已保存').length,
    1,
    'A saved shows one toast',
  )
  const closesAfterA = emitted.filter(
    (event) => event[0] === 'update:open',
  ).length

  // The parent closes and reopens for a new operation.
  props.open = false
  await vue.nextTick()
  props.open = true
  await vue.nextTick()

  // New export B: authoritatively pending, own request id.
  await state.runExport()
  assert.equal(saveIds.length, 2)
  assert.equal(state.phase.value, 'save_result_unknown')
  assert.equal(state.unresolvedKind.value, 'pending')
  assert.equal(state.nativeBusy.value, true)

  delayedQ1.resolve({ status: 'saved', filename: 'A.docx', bytes: 3 })
  await q1
  await settle()
  // B keeps its own state / mutex / filename: the old A result is discarded.
  assert.equal(state.phase.value, 'save_result_unknown')
  assert.equal(state.unresolvedKind.value, 'pending')
  assert.equal(state.nativeBusy.value, true)
  assert.equal(busyEvents(emitted).at(-1), true, 'B stays busy for the shell')
  assert.equal(state.savedFilename.value, '', 'the old filename never lands on B')
  assert.doesNotMatch(state.resultText.value, /A\.docx/)
  assert.match(state.resultText.value, /待核对|进行中/)

  // B keeps its id/mutex: no close, no range change, no third save.
  state.close()
  assert.equal(
    emitted.filter((event) => event[0] === 'update:open').length,
    closesAfterA,
    'A saved already closed; B pending has no extra close',
  )
  assert.equal(
    harness.messages.filter((message) => message === '文件已保存').length,
    1,
    'a late old saved reply never duplicates the saved toast',
  )
  state.setMode('month')
  await vue.nextTick()
  assert.equal(state.mode.value, 'week')
  state.retryFromScratch()
  await settle()
  await state.runExport()
  assert.equal(fetchCalls, 2)
  assert.equal(saveIds.length, 2)
  assert.equal(
    host.calls.filter((call) => call.name === 'save_docx').length,
    2,
    'no third native save while B is unresolved',
  )
  ok('export: a late query from the old operation never unlocks the new pending save')
}

async function testExportSameOperationOutOfOrderNeverRollsBack() {
  // Both queries answer for the same operation; Q2 reports the terminal saved
  // first and Q1's late pending must never roll the terminal state back (R6).
  const delayedQ1 = deferred()
  let queryCalls = 0
  const { state, emitted } = await mountExport({
    fetchImpl: async () => exportResponse(),
    saveDocx: async () => ({ status: 'pending' }),
    saveResult: async () => {
      queryCalls += 1
      if (queryCalls === 1) return delayedQ1.promise
      return { status: 'saved', filename: 'A.docx', bytes: 3 }
    },
  })
  await state.runExport()
  assert.equal(state.unresolvedKind.value, 'pending')
  const q1 = state.queryLastResult()
  await state.queryLastResult()
  assert.equal(state.phase.value, 'saved')

  delayedQ1.resolve({ status: 'pending' })
  await q1
  await settle()
  assert.equal(state.phase.value, 'saved', 'a terminal state never rolls back')
  assert.equal(state.unresolvedKind.value, null)
  assert.equal(state.nativeBusy.value, false)
  assert.equal(busyEvents(emitted).at(-1), false)
  assert.match(state.resultText.value, /已保存/)
  ok('export: same-id out-of-order queries never roll a terminal state back')
}

async function testExportQueryFailureKeepsPendingAndNeverUnlocks() {
  let mode = 'fail'
  const { state, emitted } = await mountExport({
    fetchImpl: async () => exportResponse(),
    saveDocx: async () => ({ status: 'pending' }),
    saveResult: async () => {
      if (mode === 'fail') throw new Error('query lost')
      return { status: 'unknown' }
    },
  })
  await state.runExport()
  assert.equal(state.unresolvedKind.value, 'pending')
  await state.queryLastResult()
  // A failed query communicates nothing: it never downgrades the explicit
  // pending answer and never unlocks the file check.
  assert.equal(state.unresolvedKind.value, 'pending')
  assert.equal(state.nativeBusy.value, true)
  state.confirmFileChecked()
  assert.equal(state.nativeBusy.value, true, 'the file check cannot release pending')
  // A later explicit unknown answer opens the defined file-check recovery.
  mode = 'unknown'
  await state.queryLastResult()
  assert.equal(state.unresolvedKind.value, 'unknown')
  state.confirmFileChecked()
  assert.equal(state.nativeBusy.value, false)
  await settle()
  assert.equal(busyEvents(emitted).at(-1), false)
  ok('export: a failed query keeps pending and never unlocks; explicit unknown recovers')
}

async function testExportTerminalRetryBindsToTheNewOperation() {
  let fetchCalls = 0
  let queryCalls = 0
  const saveIds = []
  const { state, emitted } = await mountExport({
    fetchImpl: async () => {
      fetchCalls += 1
      return exportResponse()
    },
    saveDocx: async (payload) => {
      saveIds.push(payload.request_id)
      if (saveIds.length === 1) return { status: 'failed', message: '注入占用' }
      return { status: 'saved', filename: 'B.docx', bytes: 3 }
    },
    saveResult: async () => {
      queryCalls += 1
      return { status: 'unknown' }
    },
  })
  await state.runExport()
  assert.equal(state.phase.value, 'save_failed')
  assert.equal(state.nativeBusy.value, false)
  // The old operation is terminal: a query for it is a read-only no-op that
  // never reopens its state.
  await state.queryLastResult()
  assert.equal(state.phase.value, 'save_failed')
  assert.equal(state.nativeBusy.value, false)
  assert.equal(queryCalls, 0)

  // The explicit retry is a new operation with its own request id; only its
  // result lands.
  state.retryFromScratch()
  await waitUntil(() => state.phase.value === 'saved', 'retry export')
  assert.equal(fetchCalls, 2)
  assert.equal(saveIds.length, 2)
  assert.notEqual(saveIds[0], saveIds[1])
  assert.match(state.resultText.value, /B\.docx/)
  await settle()
  assert.equal(busyEvents(emitted).at(-1), false)
  ok('export: a terminal retry starts a new operation and applies only its result')
}

async function testExportRetiredQueryLoadingNeverBlocksNewOperation() {
  // A explicit unknown; the user queries (Q1) and the reply never arrives;
  // the user checks the file; the dialog closes / reopens; the new operation
  // B is pending. B must not inherit A's query loading: the control binding
  // that drives the query button's loading/disabled state must be idle, and
  // B must be queryable through the same path the button uses (R6, §12.3).
  const hung = deferred()
  const saveIds = []
  const queryIds = []
  const { state, emitted, props } = await mountExport({
    fetchImpl: async () => exportResponse(),
    saveDocx: async (payload) => {
      saveIds.push(payload.request_id)
      return { status: saveIds.length === 1 ? 'unknown' : 'pending' }
    },
    saveResult: async (payload) => {
      queryIds.push(payload.request_id)
      if (payload.request_id === saveIds[0]) return hung.promise
      return { status: 'saved', filename: 'B.docx', bytes: 3 }
    },
  })
  await state.runExport()
  assert.equal(state.unresolvedKind.value, 'unknown')
  const qA = state.queryLastResult()
  await settle()
  assert.equal(
    state.queriesInFlight.value,
    1,
    'Q1 owns the query-button loading while its operation is current',
  )
  state.confirmFileChecked()
  await settle()
  assert.equal(state.nativeBusy.value, false)
  assert.equal(
    state.queriesInFlight.value,
    0,
    'the explicit file check retires the old query loading',
  )
  // Legal dialog close / reopen (the parent toggles the open prop).
  state.close()
  props.open = false
  await vue.nextTick()
  props.open = true
  await vue.nextTick()
  await state.runExport()
  assert.equal(saveIds.length, 2)
  assert.equal(state.nativeBusy.value, true)
  assert.equal(state.unresolvedKind.value, 'pending')
  assert.equal(
    state.queriesInFlight.value,
    0,
    'B must not inherit query loading from the retired A operation',
  )
  // B is queryable (the code path the actual button click runs).
  await state.queryLastResult()
  assert.equal(state.phase.value, 'saved')
  assert.equal(state.savedFilename.value, 'B.docx')
  assert.equal(state.queriesInFlight.value, 0)
  assert.deepEqual(queryIds, [saveIds[0], saveIds[1]])
  // The retired Q1 returning late neither changes B nor the loading count.
  hung.resolve({ status: 'saved', filename: 'A.docx', bytes: 3 })
  await qA
  await settle()
  assert.equal(state.savedFilename.value, 'B.docx')
  assert.equal(state.phase.value, 'saved')
  assert.equal(
    state.queriesInFlight.value,
    0,
    'a retired query never decrements the new generation loading',
  )
  assert.equal(busyEvents(emitted).at(-1), false)
  ok('export: a retired query loading never blocks the new operation')
}

async function testExportRetiredQueryFailureNeverTouchesNewOperation() {
  // Same retired-loading path with the old Q1 rejecting: the failure must
  // not unlock, not touch B's result and not disturb B's loading count.
  const hung = deferred()
  const saveIds = []
  const { state, props } = await mountExport({
    fetchImpl: async () => exportResponse(),
    saveDocx: async (payload) => {
      saveIds.push(payload.request_id)
      return { status: saveIds.length === 1 ? 'unknown' : 'pending' }
    },
    saveResult: async (payload) => {
      if (payload.request_id === saveIds[0]) return hung.promise
      return { status: 'saved', filename: 'B.docx', bytes: 3 }
    },
  })
  await state.runExport()
  assert.equal(state.unresolvedKind.value, 'unknown')
  const qA = state.queryLastResult()
  await settle()
  state.confirmFileChecked()
  state.close()
  props.open = false
  await vue.nextTick()
  props.open = true
  await vue.nextTick()
  await state.runExport()
  assert.equal(state.unresolvedKind.value, 'pending')
  assert.equal(state.queriesInFlight.value, 0)
  await state.queryLastResult()
  assert.equal(state.phase.value, 'saved')
  assert.equal(state.savedFilename.value, 'B.docx')
  hung.reject(new Error('late lost reply'))
  await qA
  await settle()
  assert.equal(state.phase.value, 'saved')
  assert.equal(state.savedFilename.value, 'B.docx')
  assert.equal(state.queriesInFlight.value, 0)
  assert.equal(state.nativeBusy.value, false)
  ok('export: a retired query failure never touches the new operation')
}

// ---------------------------------------------------------------------------
// D1 entry locale (#2)
// ---------------------------------------------------------------------------

async function testD1EntryUsesChineseElementPlusLocale() {
  const mainSource = fs.readFileSync(path.join(d1Dir, 'main.ts'), 'utf8')
  assert.match(
    mainSource,
    /import zhCn from 'element-plus\/es\/locale\/lang\/zh-cn'/,
  )
  assert.match(
    mainSource,
    /app\.use\(ElementPlus,\s*\{\s*locale:\s*zhCn\s*\}\)/,
  )

  const datepicker = zhCn.el.datepicker
  assert.equal(zhCn.name, 'zh-cn')
  assert.deepEqual(Object.values(datepicker.months), [
    '一月',
    '二月',
    '三月',
    '四月',
    '五月',
    '六月',
    '七月',
    '八月',
    '九月',
    '十月',
    '十一月',
    '十二月',
  ])
  assert.deepEqual(datepicker.weeks, {
    sun: '日',
    mon: '一',
    tue: '二',
    wed: '三',
    thu: '四',
    fri: '五',
    sat: '六',
  })
  assert.deepEqual(
    {
      now: datepicker.now,
      today: datepicker.today,
      confirm: datepicker.confirm,
      cancel: datepicker.cancel,
      clear: datepicker.clear,
    },
    {
      now: '此刻',
      today: '今天',
      confirm: '确定',
      cancel: '取消',
      clear: '清空',
    },
  )

  const setupSource = fs.readFileSync(
    path.join(d1Dir, 'views/SetupView.vue'),
    'utf8',
  )
  const settingsSource = fs.readFileSync(
    path.join(d1Dir, 'views/SettingsView.vue'),
    'utf8',
  )
  const collaborationSource = fs.readFileSync(
    path.join(d1Dir, 'views/CollaborationPanel.vue'),
    'utf8',
  )
  for (const source of [setupSource, settingsSource]) {
    assert.match(source, /<el-date-picker/)
    assert.match(source, /value-format="YYYY-MM-DD"/)
    assert.match(source, /type="daterange"/)
  }
  assert.match(settingsSource, /type="date"/)
  assert.match(setupSource, /value\.range\.length !== 2/)
  assert.match(setupSource, /请选择学期起止日期/)
  assert.match(settingsSource, /newTermRange\.value\.length !== 2/)
  assert.match(settingsSource, /请填写学期名称与起止日期/)
  assert.match(setupSource, /class-picker[\s\S]*flex-wrap: wrap/)
  assert.match(setupSource, /aria-live="polite"/)
  assert.match(settingsSource, /settings-class-summary/)
  const aiPanelSource = fs.readFileSync(
    path.join(d1Dir, 'views/AiSettingsPanel.vue'),
    'utf8',
  )
  const aiProviderIndex = aiPanelSource.indexOf(
    'data-d1="settings-group-ai-provider"',
  )
  const aiPromptsIndex = aiPanelSource.indexOf(
    'data-d1="settings-group-ai-prompts"',
  )
  assert.ok(aiProviderIndex > -1 && aiPromptsIndex > aiProviderIndex)
  const aiComponentIndex = settingsSource.indexOf('<AiSettingsPanel')
  const gameGroupIndex = settingsSource.indexOf('data-d1="settings-group-games"')
  assert.ok(aiComponentIndex > -1 && gameGroupIndex > aiComponentIndex)
  assert.ok(!collaborationSource.includes('（低频）'))
  ok('D1 entry installs the locked Element Plus zh-CN locale and first-run/settings layout')
}

function apiResponse(status, body) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  }
}

async function testSetupStartsAtTeacherAfterServicesWereDisplayedOnce() {
  const harness = new Harness({ fetchImpl: async () => apiResponse(404, {}) })
  const first = harness.setup('views/SetupView.vue', {
    context: null,
    setupServicesSeen: false,
  })
  harness.runMounted()
  await settle()
  assert.equal(first.state.stage.value, 'services')
  assert.equal(
    first.emitted.filter(([event]) => event === 'services-seen').length,
    1,
    'actual first wizard display is recorded without a click',
  )

  const secondHarness = new Harness({ fetchImpl: async () => apiResponse(404, {}) })
  const second = secondHarness.setup('views/SetupView.vue', {
    context: null,
    setupServicesSeen: true,
  })
  secondHarness.runMounted()
  await settle()
  assert.equal(second.state.stage.value, 'teacher')
  assert.equal(
    second.emitted.filter(([event]) => event === 'services-seen').length,
    0,
    'a recorded wizard display is not rewritten on every launch',
  )
  assert.equal(
    second.state.returnToServices(),
    undefined,
  )
  assert.equal(second.state.stage.value, 'services')
  ok('first-run teacher form starts after the wizard was seen, with manual return to services')
}

async function testReplayLocalSettingsLoadAndWriteOnlyExplicitChanges() {
  const calls = []
  const fetchImpl = async (url, init = {}) => {
    const method = String(init.method || 'GET').toUpperCase()
    const body = init.body ? JSON.parse(String(init.body)) : undefined
    if (method === 'GET' && url === '/api/local/ai/config') {
      return apiResponse(200, {
        ai_config_version: 3,
        protocol_id: 'chat_completions_v1',
        base_url: 'https://api.deepseek.com',
        model: 'deepseek-flash',
        has_secret: true,
        configured: true,
        ready: true,
        reason: null,
      })
    }
    if (url === '/api/local/todos/desktop-preferences') {
      calls.push({ method, url, body })
      const current = {
        autoSaveMinutes: 10,
        todoSyncMinutes: 15,
        firstRunGuideSeen: true,
        dailyShareChoice: 'unset',
        showCompletedTodos: false,
      }
      if (method === 'GET') return apiResponse(200, current)
      if (method === 'PUT') return apiResponse(200, { ...current, ...body })
    }
    return apiResponse(404, { error: { code: 'NOT_FOUND', message: 'no route' } })
  }
  const harness = new Harness({ fetchImpl })
  harness.window.pywebview = {
    api: {
      async webdav_get_config() {
        return {
          available: true,
          config: {
            configured: true,
            url: 'https://dav.example/backup/',
            username: 'teacher',
            password_available: true,
          },
        }
      },
      async get_backup_schedule() {
        return {
          schedule: {
            enabled: true,
            destination: 'local',
            local_time: '08:20',
            interval_hours: 2,
            interval_days: 1,
            folder_display: '合成备份',
            encrypted: true,
            last_success: '2026-12-02T08:20:00Z',
            last_error: null,
          },
        }
      },
      async set_backup_schedule(payload) {
        calls.push({ method: 'SCHEDULE', payload })
        return {
          ok: true,
          schedule: {
            enabled: payload.enabled,
            destination: payload.destination,
            local_time: payload.local_time,
            interval_hours: payload.interval_hours,
            interval_days: 1,
            folder_display: '合成备份',
            encrypted: payload.encrypted,
            last_success: '2026-12-02T09:15:00Z',
            last_error: null,
          },
        }
      },
      async choose_backup_schedule_folder() {
        return { folder_id: 'folder-1', display_name: '合成备份' }
      },
    },
  }
  const { state, emitted } = harness.setup('views/SetupServicesStep.vue', {
    mode: 'replay',
    profileId: 'u1',
  })
  harness.runMounted()
  await settle()
  assert.equal(state.autoSaveMinutes.value, 10)
  assert.equal(state.autoSaveLoaded.value, true)
  assert.equal(state.localBackup.localTime, '08:20')
  assert.equal(state.localBackup.intervalHours, 2)
  assert.equal(state.localBackup.folderDisplay, '合成备份')
  assert.equal(state.localPlanState.value, 'ready')

  state.finish()
  await settle()
  assert.equal(emitted.filter(([event]) => event === 'finished').length, 1)
  assert.equal(
    calls.some((call) => call.method === 'PUT' || call.method === 'SCHEDULE'),
    false,
    'untouched replay does not rewrite autosave or the existing plan',
  )

  state.autoSaveMinutes.value = 0
  state.markAutoSave()
  state.finish()
  await settle()
  const puts = calls.filter((call) => call.method === 'PUT')
  assert.equal(puts.length, 1, 'explicit disable is saved once')
  assert.equal(puts[0].body.autoSaveMinutes, 0)
  assert.equal(
    calls.some((call) => call.method === 'SCHEDULE'),
    false,
    'autosave-only change keeps the backup plan untouched',
  )

  state.localBackup.localTime = '09:15'
  state.localBackup.intervalHours = 1
  state.markLocalBackup()
  state.finish()
  await settle()
  const saves = calls.filter((call) => call.method === 'SCHEDULE')
  assert.equal(saves.length, 1)
  assert.equal(saves[0].payload.encrypted, true)
  assert.equal(saves[0].payload.explicit_plaintext, false)
  assert.equal(saves[0].payload.local_time, '09:15')
  assert.equal(saves[0].payload.interval_hours, 1)
  assert.equal(
    calls.filter((call) => call.method === 'PUT').length,
    1,
    'retrying a later change does not rewrite the already-applied autosave',
  )
  ok('replay loads current local settings and writes only explicit autosave/plan changes')
}

async function testReplayNeverRewritesCloudOrDisabledPlansWhenUntouched() {
  async function runScenario(schedule) {
    const calls = []
    const fetchImpl = async (url, init = {}) => {
      const method = String(init.method || 'GET').toUpperCase()
      const body = init.body ? JSON.parse(String(init.body)) : undefined
      if (method === 'GET' && url === '/api/local/ai/config') {
        return apiResponse(200, {
          ai_config_version: 2,
          protocol_id: 'chat_completions_v1',
          base_url: 'https://api.deepseek.com',
          model: 'deepseek-flash',
          has_secret: true,
          configured: true,
          ready: true,
          reason: null,
        })
      }
      if (url === '/api/local/todos/desktop-preferences') {
        calls.push({ method, url, body })
        const current = {
          autoSaveMinutes: 0,
          todoSyncMinutes: 15,
          firstRunGuideSeen: true,
          dailyShareChoice: 'unset',
          showCompletedTodos: false,
        }
        if (method === 'GET') return apiResponse(200, current)
        if (method === 'PUT') return apiResponse(200, { ...current, ...body })
      }
      return apiResponse(404, { error: { code: 'NOT_FOUND', message: 'no route' } })
    }
    const harness = new Harness({ fetchImpl })
    harness.window.pywebview = {
      api: {
        async webdav_get_config() {
          return {
            available: true,
            config: {
              configured: true,
              url: 'https://dav.example/backup/',
              username: 'teacher',
              password_available: true,
            },
          }
        },
        async get_backup_schedule() {
          return { schedule }
        },
        async set_backup_schedule(payload) {
          calls.push({ method: 'SCHEDULE', payload })
          return { ok: true, schedule: { ...schedule, ...payload } }
        },
      },
    }
    const { state, emitted } = harness.setup('views/SetupServicesStep.vue', {
      mode: 'replay',
      profileId: 'u1',
    })
    harness.runMounted()
    await settle()
    assert.equal(state.autoSaveMinutes.value, 0)
    assert.equal(state.localBackup.intervalHours, 6)
    state.finish()
    await settle()
    assert.equal(emitted.filter(([event]) => event === 'finished').length, 1)
    assert.equal(
      calls.some((call) => call.method === 'PUT' || call.method === 'SCHEDULE'),
      false,
      'untouched replay keeps 0 autosave and the existing plan byte-equivalent',
    )
    return state
  }

  const cloud = await runScenario({
    enabled: true,
    destination: 'webdav',
    local_time: '06:30',
    interval_hours: 6,
    interval_days: 1,
    folder_display: '',
    encrypted: true,
    last_success: null,
    last_error: null,
  })
  assert.equal(cloud.localBackupManagedElsewhere.value, true)
  assert.equal(cloud.localBackup.enabled, true)

  const disabled = await runScenario({
    enabled: false,
    destination: 'local',
    local_time: '06:30',
    interval_hours: 6,
    interval_days: 1,
    folder_display: '已有目录',
    encrypted: false,
    last_success: null,
    last_error: null,
  })
  assert.equal(disabled.localBackupManagedElsewhere.value, false)
  assert.equal(disabled.localBackup.enabled, false)
  assert.equal(disabled.localPlanState.value, 'unset')
  ok('replay reads but never rewrites cloud, custom-interval or disabled plans when untouched')
}

async function testCloudTargetStatusDrivesLocalBackupRecommendation() {
  async function runScenario({ webdav, nextcloud, nextcloudInstalled = true }) {
    const harness = new Harness({ fetchImpl: async () => apiResponse(404, {}) })
    harness.window.pywebview = {
      api: {
        async webdav_get_config() {
          if (webdav === 'error') throw new Error('合成 WebDAV 读取失败')
          return {
            available: true,
            config: webdav,
          }
        },
        async nextcloud_get_config() {
          if (nextcloud === 'error') throw new Error('合成 Nextcloud 读取失败')
          return {
            available: true,
            config: nextcloud,
          }
        },
        async get_backup_schedule() {
          return {
            schedule: {
              enabled: false,
              destination: 'local',
              local_time: '02:00',
              interval_hours: 1,
              interval_days: 1,
              encrypted: true,
              last_success: null,
              last_error: null,
            },
          }
        },
      },
    }
    const { state } = harness.setup('views/SetupServicesStep.vue', {
      mode: 'first-run',
      nextcloudInstalled,
    })
    harness.runMounted()
    await settle()
    return state
  }

  const none = await runScenario({
    webdav: { configured: false, passwordAvailable: false },
    nextcloud: { configured: false, passwordAvailable: false },
  })
  assert.equal(none.noCloudBackupTargets.value, true)
  assert.deepEqual([...none.cloudTargetLabels.value], [])
  assert.equal(none.webdavConfigStatus.value, 'ready')
  assert.equal(none.nextcloudConfigStatus.value, 'ready')

  const webdav = await runScenario({
    webdav: {
      configured: true,
      passwordAvailable: true,
      url: 'https://dav.example/backup/',
    },
    nextcloud: { configured: false, passwordAvailable: false },
  })
  assert.equal(webdav.noCloudBackupTargets.value, false)
  assert.deepEqual([...webdav.cloudTargetLabels.value], ['WebDAV'])

  const nextcloud = await runScenario({
    webdav: { configured: false, passwordAvailable: false },
    nextcloud: {
      configured: true,
      passwordAvailable: true,
      url: 'https://cloud.example/remote.php/dav/files/teacher/',
    },
  })
  assert.equal(nextcloud.noCloudBackupTargets.value, false)
  assert.deepEqual([...nextcloud.cloudTargetLabels.value], ['Nextcloud'])

  const draft = await runScenario({
    webdav: { configured: false, passwordAvailable: false },
    nextcloud: { configured: false, passwordAvailable: false },
  })
  draft.webdavChoice.value = 'yes'
  await settle()
  assert.equal(draft.noCloudBackupTargets.value, false)
  assert.deepEqual([...draft.cloudTargetLabels.value], ['WebDAV（正在配置）'])

  const failed = await runScenario({
    webdav: { configured: false, passwordAvailable: false },
    nextcloud: 'error',
  })
  assert.equal(failed.nextcloudConfigStatus.value, 'error')
  assert.match(failed.nextcloudConfigError.value, /Nextcloud/)
  assert.equal(failed.noCloudBackupTargets.value, false)
  assert.equal(failed.cloudTargetLabels.value.length, 0)

  const invalid = await runScenario({
    webdav: {
      configured: true,
      passwordAvailable: false,
      detail: '本机保存的 WebDAV 密码不可用',
    },
    nextcloud: { configured: false, passwordAvailable: false },
  })
  assert.equal(invalid.webdavCredentialsUnavailable.value, true)
  assert.deepEqual([...invalid.cloudTargetLabels.value], ['WebDAV'])
  assert.equal(invalid.noCloudBackupTargets.value, false)

  const off = await runScenario({
    webdav: { configured: false, passwordAvailable: false },
    nextcloud: { configured: true, passwordAvailable: true },
    nextcloudInstalled: false,
  })
  // A fresh deselected install never probes Nextcloud: the mock above would
  // report a configured account, but the OFF component keeps it unknown and
  // never advertises it. Generic WebDAV/local backup stays available.
  assert.equal(off.nextcloudConfigStatus.value, 'unavailable')
  assert.deepEqual([...off.cloudTargetLabels.value], [])
  assert.equal(off.noCloudBackupTargets.value, true)
  const setupSfc = fs.readFileSync(
    path.join(d1Dir, 'views/SetupServicesStep.vue'), 'utf8')
  assert.match(setupSfc, /未配置 WebDAV 时/)
  assert.match(setupSfc, /尚未配置 WebDAV，建议开启本地自动保存和每小时完整备份/)
  assert.doesNotMatch(setupSfc, /尚未配置 WebDAV 或 Nextcloud，建议开启本地自动保存和每小时完整备份'\s*"\s*\/>/)
  ok('cloud target detection separates none, WebDAV, Nextcloud, drafts, read failure, invalid credentials and OFF component')
}

async function testFirstRunWizardCollectsLocalAutosaveAndBackup() {
  const hostCalls = []
  const harness = new Harness({ fetchImpl: async () => apiResponse(404, {}) })
  harness.window.pywebview = {
    api: {
      async webdav_get_config() {
        return { available: false, config: { configured: false, password_available: false } }
      },
      async get_backup_schedule() {
        return {
          schedule: {
            enabled: false,
            destination: 'local',
            local_time: '02:00',
            interval_hours: 24,
            interval_days: 1,
            encrypted: true,
          },
        }
      },
      async choose_backup_schedule_folder() {
        hostCalls.push({ method: 'choose' })
        return { folder_id: 'folder-local-1', display_name: 'D:/合成备份' }
      },
      async set_backup_schedule(payload) {
        hostCalls.push({ method: 'save', payload })
        return { schedule: { ...payload, folder_display: 'D:/合成备份' } }
      },
    },
  }
  const { state, emitted } = harness.setup('views/SetupServicesStep.vue', {
    mode: 'first-run',
  })
  harness.runMounted()
  await settle()

  state.skipAi()
  state.chooseWebdav('no')
  state.autoSaveMinutes.value = 1
  state.markAutoSave()
  state.onLocalBackupEnabled(true)
  await state.chooseLocalBackupFolder()
  state.localBackup.localTime = '03:30'
  state.localBackup.intervalHours = 1
  state.localBackup.password = 'synthetic-schedule-password'
  state.markLocalBackup()
  state.finish()

  const collected = emitted.filter(([event]) => event === 'collected').at(-1)?.[1]
  assert.ok(collected)
  assert.equal(collected.local.autoSaveMinutes, 1)
  assert.equal(collected.local.backup.enabled, true)
  assert.equal(collected.local.backup.folderId, 'folder-local-1')
  assert.equal(collected.local.backup.localTime, '03:30')
  assert.equal(collected.local.backup.intervalHours, 1, 'local plan defaults to one hour')
  assert.equal(collected.local.backup.encrypted, true)
  assert.equal(collected.local.backup.password, 'synthetic-schedule-password')
  assert.equal(
    hostCalls.some((call) => call.method === 'save'),
    false,
    'first-run only collects; it never writes before the profile exists',
  )
  ok('first-run wizard collects autosave and a one-hour local backup plan without early host writes')
}

async function testFirstRunLocalSettingsApplyAfterProfileOnce() {
  const calls = []
  const scheduleCalls = []
  const fetchImpl = async (url, init = {}) => {
    const method = String(init.method || 'GET').toUpperCase()
    const body = init.body ? JSON.parse(String(init.body)) : undefined
    calls.push({ method, url, body })
    if (method === 'POST' && url === '/api/local/initialize') {
      return apiResponse(201, contextFixture())
    }
    if (url === '/api/local/todos/desktop-preferences') {
      const current = {
        autoSaveMinutes: 5,
        todoSyncMinutes: 15,
        firstRunGuideSeen: false,
        dailyShareChoice: 'unset',
        showCompletedTodos: false,
      }
      if (method === 'GET') return apiResponse(200, current)
      if (method === 'PUT') return apiResponse(200, { ...current, ...body })
    }
    return apiResponse(404, { error: { code: 'NOT_FOUND', message: 'no route' } })
  }
  const harness = new Harness({ fetchImpl })
  harness.window.pywebview = {
    api: {
      async set_backup_schedule(payload) {
        scheduleCalls.push(payload)
        return {
          schedule: {
            enabled: payload.enabled,
            destination: payload.destination,
            local_time: payload.local_time,
            interval_hours: payload.interval_hours,
            encrypted: payload.encrypted !== false,
            folder_display: 'D:/合成备份',
          },
        }
      },
    },
  }
  const { state, emitted } = harness.setup('views/SetupView.vue', { context: null })
  state.stage.value = 'teacher'
  state.form.value = {
    display_name: '王老师',
    grade: 'middle',
    class_number: 1,
    term_name: '秋季学期',
    range: ['2026-09-01', '2027-01-31'],
    school_name: '',
  }
  state.serviceResult.value = {
    ai: null,
    webdav: null,
    local: {
      autoSaveMinutes: 1,
      backup: {
        enabled: true,
        localTime: '03:30',
        intervalHours: 1,
        folderId: 'folder-local-1',
        folderDisplay: 'D:/合成备份',
        encrypted: true,
        password: 'synthetic-schedule-password',
        plaintextAcknowledged: false,
      },
    },
  }

  await state.submit()

  const put = calls.find(
    (call) => call.method === 'PUT' && call.url === '/api/local/todos/desktop-preferences',
  )
  assert.ok(put, 'autosave is applied through the profile-bound preference API')
  assert.equal(put.body.autoSaveMinutes, 1)
  assert.equal(scheduleCalls.length, 1)
  const saved = scheduleCalls[0]
  assert.equal(saved.enabled, true)
  assert.equal(saved.destination, 'local')
  assert.equal(saved.local_time, '03:30')
  assert.equal(saved.interval_hours, 1)
  assert.equal(saved.interval_days, 1)
  assert.equal(saved.folder_id, 'folder-local-1')
  assert.equal(saved.password, 'synthetic-schedule-password')
  assert.equal(saved.encrypted, true)
  assert.equal(saved.explicit_plaintext, false)
  assert.equal(emitted.filter(([event]) => event === 'initialized').length, 1)
  ok('first-run local settings apply once after the single profile initialization')
}

async function testFirstRunServicesWaitForProfileAndRetryOnlyRemainingWrites() {
  let initializeCount = 0
  let failPatch = true
  const patchBodies = []
  const fetchImpl = async (url, init = {}) => {
    const method = String(init.method || 'GET').toUpperCase()
    const body = init.body ? JSON.parse(String(init.body)) : undefined
    if (method === 'POST' && url === '/api/local/initialize') {
      initializeCount += 1
      return apiResponse(201, contextFixture())
    }
    if (method === 'PATCH' && url === '/api/local/ai/config') {
      patchBodies.push(body)
      if (failPatch) {
        return apiResponse(500, {
          error: { code: 'SYNTHETIC_FAILURE', message: '合成 AI 配置失败' },
        })
      }
      return apiResponse(200, {
        ai_config_version: 1,
        protocol_id: 'chat_completions_v1',
        base_url: body.base_url,
        model: body.model,
        has_secret: true,
        configured: true,
        ready: true,
        reason: null,
      })
    }
    if (method === 'GET' && String(url).startsWith('/api/local/ai/operations/')) {
      return apiResponse(404, {
        error: { code: 'AI_OPERATION_NOT_FOUND', message: '未找到操作回执' },
      })
    }
    return apiResponse(404, { error: { code: 'NOT_FOUND', message: 'no route' } })
  }
  const harness = new Harness({ fetchImpl })
  const { state, emitted } = harness.setup('views/SetupView.vue', { context: null })
  state.stage.value = 'teacher'
  state.form.value = {
    display_name: '王老师',
    grade: 'middle',
    class_number: 1,
    term_name: '秋季学期',
    range: ['2026-09-01', '2027-01-31'],
    school_name: '',
  }
  state.serviceResult.value = {
    ai: {
      draft: {
        baseUrl: 'https://api.deepseek.com',
        model: 'deepseek-flash',
        secret: 'sk-synthetic',
      },
      expectedVersion: 0,
    },
    webdav: null,
  }

  await state.submit()
  assert.equal(initializeCount, 1, 'one real profile initialization')
  assert.equal(patchBodies.length, 1, 'AI config attempted once')
  assert.match(state.errorText.value, /教师档案已创建/)
  assert.equal(
    emitted.filter(([event]) => event === 'initialized').length,
    0,
    'partial service failure does not enter the workbench yet',
  )

  failPatch = false
  await state.submit()
  assert.equal(initializeCount, 1, 'retry never duplicates profile initialization')
  assert.equal(patchBodies.length, 2)
  assert.equal(
    patchBodies[0].request_id,
    patchBodies[1].request_id,
    'the same AI request id survives the failed retry',
  )
  assert.equal(patchBodies[1].secret, 'sk-synthetic')
  assert.equal(
    emitted.filter(([event]) => event === 'initialized').length,
    1,
    'successful retry emits exactly one initialized context',
  )
  ok('first-run services: saved after one profile init; failure retries only the remaining AI write')
}

async function testReplayUpdatesOnlyExplicitAiAndWebdavChanges() {
  const calls = []
  const fetchImpl = async (url, init = {}) => {
    const method = String(init.method || 'GET').toUpperCase()
    const body = init.body ? JSON.parse(String(init.body)) : undefined
    calls.push({ method, url, body })
    if (method === 'GET' && url === '/api/local/ai/config') {
      return apiResponse(200, {
        ai_config_version: 4,
        protocol_id: 'chat_completions_v1',
        base_url: 'https://api.deepseek.com',
        model: 'deepseek-flash',
        has_secret: true,
        configured: true,
        ready: true,
        reason: null,
      })
    }
    if (method === 'PATCH' && url === '/api/local/ai/config') {
      return apiResponse(200, {
        ai_config_version: 5,
        protocol_id: 'chat_completions_v1',
        base_url: body.base_url,
        model: body.model,
        has_secret: true,
        configured: true,
        ready: true,
        reason: null,
      })
    }
    return apiResponse(404, { error: { code: 'NOT_FOUND', message: 'no route' } })
  }
  const harness = new Harness({ fetchImpl })
  harness.window.pywebview = {
    api: {
      async webdav_get_config() {
        return {
          available: true,
          config: {
            configured: true,
            url: 'https://data.cstcloud.cn/dav/',
            username: 'teacher',
            password_available: true,
          },
        }
      },
      async save_webdav_config(payload) {
        calls.push({ method: 'HOST', url: 'save_webdav_config', body: payload })
        return {
          ok: true,
          config: {
            configured: true,
            url: payload.url,
            username: payload.username,
            password_available: true,
          },
        }
      },
    },
  }
  const { state, emitted } = harness.setup('views/SetupServicesStep.vue', {
    mode: 'replay',
  })
  harness.runMounted()
  await settle()
  state.aiForm.model = 'deepseek-flash-updated'
  state.aiForm.secret = 'sk-updated'
  state.chooseWebdav('yes')
  state.webdavDraft.password = 'new-webdav-password'
  state.finish()
  await settle()
  const patch = calls.find((call) => call.method === 'PATCH')
  assert.ok(patch, 'explicit AI change is submitted')
  assert.equal(patch.body.expected_ai_config_version, 4)
  assert.equal(patch.body.model, 'deepseek-flash-updated')
  assert.equal(patch.body.secret, 'sk-updated')
  const save = calls.find((call) => call.url === 'save_webdav_config')
  assert.ok(save, 'explicit WebDAV update is submitted')
  assert.equal(save.body.password, 'new-webdav-password')
  assert.equal(emitted.filter(([event]) => event === 'finished').length, 1)
  ok('settings replay: explicit AI/WebDAV edits save once; unchanged fields are not cleared')
}

async function testSkippedAiCanBeReenteredAfterGoingBack() {
  const harness = new Harness({ fetchImpl: async () => apiResponse(404, {}) })
  const { state, emitted } = harness.setup('views/SetupServicesStep.vue', {
    mode: 'first-run',
  })
  harness.runMounted()
  await settle()
  state.skipAi()
  assert.equal(state.aiSkipped.value, true)
  assert.equal(state.step.value, 'webdav')
  state.step.value = 'ai'
  state.aiForm.secret = 'sk-returned'
  state.nextFromAi()
  assert.equal(state.aiSkipped.value, false)
  assert.equal(state.step.value, 'webdav')
  state.chooseWebdav('no')
  state.finish()
  const collected = emitted.filter(([event]) => event === 'collected').at(-1)?.[1]
  assert.equal(collected.ai.draft.secret, 'sk-returned')
  assert.equal(collected.webdav, null)
  ok('first-run skip: going back and filling AI clears skipped state and collects the new draft')
}

async function testReturnedFirstRunGuidePrefillsFailedMemoryDraft() {
  const harness = new Harness({ fetchImpl: async () => apiResponse(404, {}) })
  const { state, emitted } = harness.setup('views/SetupServicesStep.vue', {
    mode: 'first-run',
    initial: {
      ai: {
        draft: {
          baseUrl: 'https://bad.example/v1',
          model: 'deepseek-flash',
          secret: 'sk-bad',
        },
        expectedVersion: 0,
        },
      webdav: {
        draft: {
          enabled: true,
          url: 'https://backup.example/webdav/',
          username: 'teacher',
          password: 'bad-password',
        },
        },
    },
  })
  harness.runMounted()
  await settle()
  assert.equal(state.step.value, 'ai')
  assert.equal(state.aiForm.baseUrl, 'https://bad.example/v1')
  assert.equal(state.aiForm.secret, 'sk-bad')
  assert.equal(state.webdavChoice.value, 'yes')
  assert.equal(state.webdavDraft.url, 'https://backup.example/webdav/')
  state.aiForm.baseUrl = 'https://api.deepseek.com'
  state.aiForm.secret = 'sk-corrected'
  state.nextFromAi()
  state.finish()
  const collected = emitted.filter(([event]) => event === 'collected').at(-1)?.[1]
  assert.equal(collected.ai.draft.baseUrl, 'https://api.deepseek.com')
  assert.equal(collected.ai.draft.secret, 'sk-corrected')
  assert.equal(collected.webdav.draft.password, 'bad-password')
  ok('returned first-run guide prefills the failing memory draft and collects corrected values')
}

async function testCorrectedAiDraftAfterProfileUsesFreshRequestId() {
  let initializeCount = 0
  let failPatch = true
  const patchBodies = []
  const fetchImpl = async (url, init = {}) => {
    const method = String(init.method || 'GET').toUpperCase()
    const body = init.body ? JSON.parse(String(init.body)) : undefined
    if (method === 'POST' && url === '/api/local/initialize') {
      initializeCount += 1
      return apiResponse(201, contextFixture())
    }
    if (method === 'PATCH' && url === '/api/local/ai/config') {
      patchBodies.push(body)
      if (failPatch) {
        return apiResponse(422, {
          error: { code: 'AI_VALIDATION', message: '合成地址无效' },
        })
      }
      return apiResponse(200, {
        ai_config_version: 1,
        protocol_id: 'chat_completions_v1',
        base_url: body.base_url,
        model: body.model,
        has_secret: true,
        configured: true,
        ready: true,
        reason: null,
      })
    }
    return apiResponse(404, { error: { code: 'NOT_FOUND', message: 'no route' } })
  }
  const harness = new Harness({ fetchImpl })
  const { state, emitted } = harness.setup('views/SetupView.vue', { context: null })
  state.stage.value = 'teacher'
  state.form.value = {
    display_name: '王老师',
    grade: 'middle',
    class_number: 1,
    term_name: '秋季学期',
    range: ['2026-09-01', '2027-01-31'],
    school_name: '',
  }
  state.serviceResult.value = {
    ai: {
      draft: {
        baseUrl: 'https://bad.example/v1',
        model: 'deepseek-flash',
        secret: 'sk-bad',
      },
      expectedVersion: 0,
    },
    webdav: null,
  }
  await state.submit()
  assert.equal(initializeCount, 1)
  assert.match(state.errorText.value, /教师档案已创建/)
  state.returnToServices()
  assert.equal(state.stage.value, 'services')
  assert.equal(state.serviceResult.value.ai.draft.secret, 'sk-bad')
  state.serviceResult.value.ai.draft = {
    baseUrl: 'https://api.deepseek.com',
    model: 'deepseek-flash',
    secret: 'sk-corrected',
  }
  state.onServicesCollected(state.serviceResult.value)
  failPatch = false
  await state.submit()
  assert.equal(initializeCount, 1, 'corrected retry never re-initializes the profile')
  assert.equal(patchBodies.length, 2)
  assert.notEqual(
    patchBodies[0].request_id,
    patchBodies[1].request_id,
    'a changed payload after definite rejection gets a fresh request id',
  )
  assert.equal(patchBodies[1].base_url, 'https://api.deepseek.com')
  assert.equal(patchBodies[1].secret, 'sk-corrected')
  assert.equal(emitted.filter(([event]) => event === 'initialized').length, 1)
  ok('first-run failure: returned guide preserves the draft, changes payload/id, and retries without reinitialize')
}

async function testReplayModelOnlyKeepsKeyButOriginChangeRequiresKey() {
  const calls = []
  const fetchImpl = async (url, init = {}) => {
    const method = String(init.method || 'GET').toUpperCase()
    const body = init.body ? JSON.parse(String(init.body)) : undefined
    calls.push({ method, url, body })
    if (method === 'GET' && url === '/api/local/ai/config') {
      return apiResponse(200, {
        ai_config_version: 4,
        protocol_id: 'chat_completions_v1',
        base_url: 'https://api.deepseek.com/v1',
        model: 'deepseek-flash',
        has_secret: true,
        configured: true,
        ready: true,
        reason: null,
      })
    }
    if (method === 'PATCH' && url === '/api/local/ai/config') {
      return apiResponse(200, {
        ai_config_version: 5,
        protocol_id: 'chat_completions_v1',
        base_url: body.base_url,
        model: body.model,
        has_secret: true,
        configured: true,
        ready: true,
        reason: null,
      })
    }
    return apiResponse(404, { error: { code: 'NOT_FOUND', message: 'no route' } })
  }
  const harness = new Harness({ fetchImpl })
  harness.window.pywebview = {
    api: {
      async webdav_get_config() {
        return { available: false, config: { configured: false, password_available: false } }
      },
    },
  }
  const { state, emitted } = harness.setup('views/SetupServicesStep.vue', {
    mode: 'replay',
  })
  harness.runMounted()
  await settle()
  state.aiForm.model = 'deepseek-flash-updated'
  assert.equal(
    state.aiNeedsSecret.value,
    false,
    'same-origin model edit does not require a new key',
  )
  state.nextFromAi()
  state.chooseWebdav('no')
  state.finish()
  await settle()
  const patch = calls.find((call) => call.method === 'PATCH')
  assert.ok(patch)
  assert.equal(patch.body.model, 'deepseek-flash-updated')
  assert.equal('secret' in patch.body, false, 'blank key preserves the protected secret')
  assert.equal(emitted.filter(([event]) => event === 'finished').length, 1)

  const originHarness = new Harness({ fetchImpl })
  originHarness.window.pywebview = harness.window.pywebview
  const second = originHarness.setup('views/SetupServicesStep.vue', { mode: 'replay' })
  originHarness.runMounted()
  await settle()
  second.state.aiForm.baseUrl = 'https://other.example/v1'
  assert.equal(
    second.state.aiNeedsSecret.value,
    true,
    'changed provider origin requires a newly entered key',
  )
  second.state.nextFromAi()
  assert.equal(second.state.step.value, 'ai')
  assert.match(second.state.errorText.value, /API Key/)
  ok('settings replay: model-only edit keeps the protected key; changed origin requires a new key')
}

async function testFirstRunWebdavFailureRetriesWithoutDuplicateInitialization() {
  let initializeCount = 0
  let saveCount = 0
  let patchCount = 0
  let failSave = true
  const fetchImpl = async (url, init = {}) => {
    const method = String(init.method || 'GET').toUpperCase()
    const body = init.body ? JSON.parse(String(init.body)) : undefined
    if (method === 'POST' && url === '/api/local/initialize') {
      initializeCount += 1
      return apiResponse(201, contextFixture())
    }
    if (method === 'PATCH' && url === '/api/local/ai/config') {
      patchCount += 1
      return apiResponse(200, {
        ai_config_version: 1,
        protocol_id: 'chat_completions_v1',
        base_url: body.base_url,
        model: body.model,
        has_secret: true,
        configured: true,
        ready: true,
        reason: null,
      })
    }
    return apiResponse(404, { error: { code: 'NOT_FOUND', message: 'no route' } })
  }
  const harness = new Harness({ fetchImpl })
  harness.window.pywebview = {
    api: {
      async save_webdav_config() {
        saveCount += 1
        if (failSave) throw new Error('合成 WebDAV 连接失败')
        return {
          ok: true,
          config: {
            configured: true,
            url: 'https://data.cstcloud.cn/dav/',
            username: 'teacher',
            password_available: true,
          },
        }
      },
    },
  }
  const { state, emitted } = harness.setup('views/SetupView.vue', { context: null })
  assert.equal(state.stage.value, 'services')
  state.stage.value = 'teacher'
  state.form.value = {
    display_name: '王老师',
    grade: 'middle',
    class_number: 1,
    term_name: '秋季学期',
    range: ['2026-09-01', '2027-01-31'],
    school_name: '',
  }
  state.serviceResult.value = {
    ai: {
      draft: {
        baseUrl: 'https://api.deepseek.com',
        model: 'deepseek-flash',
        secret: 'sk-synthetic',
      },
      expectedVersion: 0,
    },
    webdav: {
      draft: {
        enabled: true,
        url: 'https://data.cstcloud.cn/dav/',
        username: 'teacher',
        password: 'synthetic-webdav-password',
      },
    },
  }
  await state.submit()
  assert.equal(initializeCount, 1)
  assert.equal(patchCount, 1)
  assert.equal(saveCount, 1)
  assert.match(state.errorText.value, /WebDAV|连接设置/)
  assert.equal(emitted.filter(([event]) => event === 'initialized').length, 0)

  failSave = false
  await state.submit()
  assert.equal(initializeCount, 1, 'WebDAV retry does not create a second profile')
  assert.equal(patchCount, 1, 'successful AI config is not rewritten on WebDAV retry')
  assert.equal(saveCount, 2)
  assert.equal(emitted.filter(([event]) => event === 'initialized').length, 1)
  ok('first-run WebDAV: failure retries after the single profile init; no duplicate registration/AI write')
}

async function testSetupServiceStepsCollectAiThenExplicitWebdavChoice() {
  const harness = new Harness({ fetchImpl: async () => apiResponse(404, {}) })
  const { state, emitted } = harness.setup('views/SetupServicesStep.vue', {
    mode: 'first-run',
  })
  harness.runMounted()
  await settle()
  assert.equal(state.step.value, 'ai')
  assert.equal(state.aiForm.baseUrl, 'https://api.deepseek.com')
  assert.equal(state.aiForm.model, 'deepseek-flash')
  assert.equal(
    state.webdavAvailable.value,
    false,
    'an unavailable host still permits a no-WebDAV path',
  )
  state.nextFromAi()
  assert.match(state.errorText.value, /API Key/)
  state.aiForm.secret = 'sk-first-run'
  state.nextFromAi()
  assert.equal(state.step.value, 'webdav')
  state.chooseWebdav('no')
  state.finish()
  const collected = emitted.filter(([event]) => event === 'collected').at(-1)?.[1]
  assert.ok(collected)
  assert.equal(collected.ai.draft.secret, 'sk-first-run')
  assert.equal(collected.ai.expectedVersion, 0)
  assert.equal(collected.webdav, null)
  ok('first-run wizard: AI defaults editable, API Key required, explicit no-WebDAV choice collects memory-only draft')
}

async function testReplayKeepsExistingAiAndWebdavWithoutReentryOrImplicitClear() {
  const calls = []
  const fetchImpl = async (url, init = {}) => {
    const method = String(init.method || 'GET').toUpperCase()
    calls.push({ method, url })
    if (method === 'GET' && url === '/api/local/ai/config') {
      return apiResponse(200, {
        ai_config_version: 4,
        protocol_id: 'chat_completions_v1',
        base_url: 'https://api.deepseek.com',
        model: 'deepseek-flash',
        has_secret: true,
        configured: true,
        ready: true,
        reason: null,
      })
    }
    return apiResponse(404, { error: { code: 'NOT_FOUND', message: 'no route' } })
  }
  const harness = new Harness({ fetchImpl })
  harness.window.pywebview = {
    api: {
      async webdav_get_config() {
        return {
          available: true,
          config: {
            configured: true,
            url: 'https://data.cstcloud.cn/dav/',
            username: 'teacher',
            password_available: true,
          },
        }
      },
      async save_webdav_config() {
        calls.push({ method: 'HOST', url: 'save_webdav_config' })
        return { ok: true, config: {} }
      },
    },
  }
  const { state, emitted } = harness.setup('views/SetupServicesStep.vue', {
    mode: 'replay',
  })
  harness.runMounted()
  await settle()
  assert.equal(state.aiForm.baseUrl, 'https://api.deepseek.com')
  assert.equal(state.aiForm.model, 'deepseek-flash')
  assert.equal(state.aiForm.secret, '', 'existing secret is never filled into the form')
  assert.equal(state.aiNeedsSecret.value, false, 'matching existing config needs no reentry')
  assert.equal(state.webdavChoice.value, 'keep')
  state.finish()
  await settle()
  assert.equal(emitted.filter(([event]) => event === 'finished').length, 1)
  assert.equal(
    calls.some((call) => call.method === 'PATCH'),
    false,
    'unchanged replay does not rewrite or clear the AI secret',
  )
  assert.equal(
    calls.some((call) => call.url === 'save_webdav_config'),
    false,
    'keep-existing WebDAV choice does not rewrite the password',
  )
  ok('settings replay: matching AI/WebDAV config proceeds without reentry and never clears implicitly')
}

async function testWorkbenchStatusAndUnsavedSyncUseBoundPageTicket() {
  const host = hostApi()
  const calls = []
  host.api.get_bootstrap = async () => ({
    bridge_protocol: 1,
    launch_token: 'T',
    page_ticket: 'ticket-test',
    document_generation: 4,
  })
  const rawWorkbench = {
    available: true,
    configured: true,
    consented: false,
    empty_root_confirmed: false,
    has_trusted_base: true,
    scope_code: 'scope_0123456789abcdef01234567',
    main_status: 'covered',
    main_text: '本机已保存内容已备份到此目标',
    main_detail: '本机已保存内容已备份到此目标；不代表其他电脑已收到。',
    parallel: [],
    local_change_seq: 7,
    covered_change_seq: 7,
    has_unuploaded_changes: false,
    has_unsaved_input: false,
    upload_unknown: false,
    uploading: false,
    package_verified_waiting_descriptor: false,
    descriptor_pending: false,
    relation_pending: false,
    restore_pending: false,
    config_pending: false,
    offline: false,
    recovery_required: false,
    last_local_save_at: '2027-01-02T16:30:00Z',
    last_confirmed_upload_at: '2027-01-02T10:00:00Z',
    last_confirmed_upload_trigger: 'scheduled',
    adopted_at: null,
    last_local_backup_at: null,
    last_plan_success_at: null,
    last_check_at: '2027-01-02T13:00:00Z',
    last_check_completed_at: '2027-01-02T13:00:00Z',
    last_check_state: 'complete',
    last_check_result: 'safe_same_source',
    last_check_reason: 'COVERED',
    last_failure: null,
    relation: { classification: 'covered', reason: 'COVERED', branch_count: 0 },
    check_id: 'check0123456789abcdef',
    first_backup_required: false,
    view_revision: 'rev_0123456789abcdef',
    actions: {
      manual_check: { available: true },
      target_consent: { available: true, binding: 'abcdefgh_12345678' },
      empty_target_root: { available: false, binding: null },
    },
  }
  host.api.get_backup_workbench_status = async () => {
    calls.push({ name: 'status' })
    return rawWorkbench
  }
  host.api.set_backup_workbench_unsaved_input = async (payload) => {
    calls.push({ name: 'unsaved', payload })
    return { ok: true, accepted: true, unsaved_input: payload.unsaved_input, seq: payload.seq }
  }
  host.api.confirm_backup_workbench_target_consent = async (payload) => {
    calls.push({ name: 'consent', payload })
    return { ok: true, consented: true }
  }
  host.api.start_backup_workbench_check = async (payload) => {
    calls.push({ name: 'check', payload })
    return { ok: true, accepted: true, check_id: 'check12345678', state: 'checking' }
  }
  const app = await mountApp({ hostCalls: host })
  app.harness.runMounted()
  await waitUntil(() => app.state.bootState.value === 'ready', 'boot')
  await waitUntil(
    () => app.state.workbenchState.value.view?.available === true,
    'workbench status loaded',
  )
  assert.equal(app.state.workbenchState.value.view.mainStatus, 'covered')
  assert.ok(calls.some((call) => call.name === 'status'))

  let dirty = true
  app.state.registerEditor({
    isDirty: () => dirty,
    identity: () => 'daily:1',
    saveCurrent: async () => 'unchanged',
  })
  await waitUntil(
    () =>
      calls.some(
        (call) =>
          call.name === 'unsaved' &&
          call.payload.unsaved_input === true &&
          call.payload.page_ticket === 'ticket-test',
      ),
    'unsaved true sync',
  )
  const trueCall = calls.find(
    (call) => call.name === 'unsaved' && call.payload.unsaved_input === true,
  )
  const initialFalse = calls.find(
    (call) => call.name === 'unsaved' && call.payload.unsaved_input === false,
  )
  assert.ok(initialFalse.payload.seq >= 1)
  assert.ok(trueCall.payload.seq > initialFalse.payload.seq)
  dirty = false
  app.state.refreshUnsavedInput()
  await waitUntil(
    () =>
      calls.some(
        (call) =>
          call.name === 'unsaved' &&
          call.payload.unsaved_input === false &&
          call.payload.seq > trueCall.payload.seq,
      ),
    'unsaved false sync',
  )
  assert.ok(
    calls
      .filter((call) => call.name === 'unsaved')
      .every((call) => call.payload.page_ticket === 'ticket-test'),
  )
  app.state.handleWorkbenchConsent('abcdefgh_12345678')
  await waitUntil(
    () => calls.some((call) => call.name === 'consent'),
    'consent action',
  )
  const consent = calls.find((call) => call.name === 'consent').payload
  assert.deepEqual({ ...consent }, { confirmed: true, binding: 'abcdefgh_12345678' })
  await waitUntil(
    () => app.state.workbenchState.value.busyAction === null,
    'consent action settled',
  )
  app.state.handleWorkbenchCheck()
  await waitUntil(() => calls.some((call) => call.name === 'check'), 'check action')
  assert.deepEqual({ ...calls.find((call) => call.name === 'check').payload }, {})

  // Old hosts without the new endpoint remain usable and never show old success.
  const oldHost = hostApi()
  const oldApp = await mountApp({ hostCalls: oldHost })
  oldApp.harness.runMounted()
  await waitUntil(() => oldApp.state.bootState.value === 'ready', 'old boot')
  await waitUntil(
    () => oldApp.state.workbenchState.value.view?.available === false,
    'old host unavailable status',
  )
  assert.equal(oldApp.state.workbenchState.value.view.mainStatus, 'unavailable')
  assert.match(oldApp.state.workbenchState.value.view.mainDetail, /尚未提供新的工作台状态/)
  assert.ok(oldHost.calls.some((call) => call.name === 'set_page_busy'))
  ok('App wires shared workbench status/actions with strict page-bound unsaved sync and old-host fallback')
}

// ---------------------------------------------------------------------------
// Runner
// ---------------------------------------------------------------------------

const tests = [
  testRestrictedReleaseHidesPausedModulesAndNavigation,
  testWorkbenchStatusAndUnsavedSyncUseBoundPageTicket,
  testSettingsCollapsesMainModuleNavigation,
  testCloseFlushesStalePageBarrierBeforeAllow,
  testCloseFailedPageBarrierDeniesImmediately,
  testCloseFailedPageBarrierNeverTouchesCanceledRequest,
  testCloseFreezesBeforeAllowAndKeepsFinalClosing,
  testCloseUnconfirmedKeepsFreezeAndId,
  testClosePendingKeepsFreezeUntilAbort,
  testCloseExplicitCanceledAndUnknownUnlock,
  testCloseWithDirtyEditorSavesFirst,
  testCloseSaveFailureDeniesPendingRequest,
  testSettingsDraftBlocksClose,
  testSettingsBackNavigatesToWorkbench,
  testWorkbenchCollaborationEntryTargetsFocusedSettings,
  testDirectCollaborationSettingsUsesLeaveGuard,
  testSettingsBlockedNoticeScrollsOnlyOnRefusal,
  testCloseLateReplyAfterCancelNotificationNeverRevives,
  testCloseWaitsForCompositionSettleBeforeCleanAllow,
  testCloseAbortedReleasesCoordinatorWhileReplyNeverReturns,
  testCloseAbortedDuringSaveKeepsSaveAndNeverExecutesOldAction,
  testCloseLateReplyWhileNewRequestPendingNeverTouchesIt,
  testCloseAbortedDuringNativeSaveWaitNeverRevivesOldRequest,
  testCloseAbortedDuringNativeSaveWaitKeepsSaveConsumed,
  testCloseNewRequestFirstRetiresNativeSaveWait,
  testCloseNewRequestRetiresCompositionSettleWait,
  testCloseNewRequestRetiresCoordinatorSave,
  testCloseNewRequestRetiresOldBridgeReplyWait,
  testCloseDelayedAbortAfterNewRequestNeverTouchesB,
  testCloseDelayedOldRequestNeverRetiresCurrentB,
  testCloseStaleRequestArrivingFirstIsRejected,
  testCloseUnconfirmedRequestAuthorityStaysSilent,
  testCloseSaveEndingDuringNewRequestVerificationKeepsReplacedASilent,
  testCloseLateFinalConfirmationNeverRetiresCurrentB,
  testCloseThreeGenerationsOnlyNewestActs,
  testCloseStaleConfirmationWithoutGenerationStaysSilent,
  testCloseFreezeBlocksNavigationUntilExplicitResult,
  testCloseFreezeDisablesWorkbenchInteraction,
  testCloseFreezeDisablesSettingsCommit,
  testIndeterminateNeverResendsOnLeave,
  testIndeterminateReconcileAdoptsCommittedSubmission,
  testCleanCompositionSaveWaitsForFinalText,
  testCloseGateTimeoutStillRechecksBeforeAllow,
  testCloseGateLateInputStaysAndKeepsInput,
  testCloseGateCompositionInputSettlesBeforeDecision,
  testOrdinaryConfirmPreviewThenOneApply,
  testTermUpdateConfirmPreviewThenApply,
  testPromotionTermsFillOnlyExplicitReadAndUniqueRange,
  testPromotionTermsIgnoreLateForeignResponse,
  testTermRenameDoesNotRewriteHistory,
  testCalendarExceptionKeepsTwoStepPreview,
  testChangedInputDuringOneClickPreviewSendsNoApply,
  testOneClickKnownConflictKeepsDraft,
  testOneClickUnknownKeepsSameRequestAndRetries,
  testOneClickUnknownReceiptQueryNeverClearsMismatch,
  testOneClickUnknownReceiptQueryResolvesSameRequest,
  testSecondOrdinaryConfirmWaitsForCommittedContext,
  testSettingsTargetsPerTermAndNoWrite,
  testSettingsGroupsStartCollapsedAndFocusExpandsAncestors,
  testCollaborationPendingFocusSelectsRedeemOrReceipt,
  testCollaborationStateSpecificFocusRoutes,
  testAiDraftTargetsCoverBusyAndPendingWrites,
  testSettingsLeaveOffersPerTargetNotice,
  testNoticeFollowsRemainingTargetsAfterPartialApply,
  testBackupEntryAndCloseRecheckOfferSameTargets,
  testFailedContextRereadKeepsQueuedDraft,
  testHigherVersionReloadRequiresFreshConfirm,
  testOlderLateReadNeverClearsGate,
  testLatePreviewNeverRestoresOldConfirmation,
  testApplyRefusedWhenInputsChangedAfterConfirmation,
  testApplyMergesOnlyAppliedFieldsKeepingOtherDrafts,
  testLateInputDuringApplyIsPreserved,
  testTermCreateApplyListsNewTermAndKeepsDrafts,
  testFirstRunServicesWaitForProfileAndRetryOnlyRemainingWrites,
  testSetupStartsAtTeacherAfterServicesWereDisplayedOnce,
  testReplayLocalSettingsLoadAndWriteOnlyExplicitChanges,
  testReplayNeverRewritesCloudOrDisabledPlansWhenUntouched,
  testCloudTargetStatusDrivesLocalBackupRecommendation,
  testFirstRunWizardCollectsLocalAutosaveAndBackup,
  testFirstRunLocalSettingsApplyAfterProfileOnce,
  testFirstRunWebdavFailureRetriesWithoutDuplicateInitialization,
  testReplayModelOnlyKeepsKeyButOriginChangeRequiresKey,
  testSkippedAiCanBeReenteredAfterGoingBack,
  testCorrectedAiDraftAfterProfileUsesFreshRequestId,
  testReturnedFirstRunGuidePrefillsFailedMemoryDraft,
  testReplayUpdatesOnlyExplicitAiAndWebdavChanges,
  testSetupServiceStepsCollectAiThenExplicitWebdavChoice,
  testReplayKeepsExistingAiAndWebdavWithoutReentryOrImplicitClear,
  testD1EntryUsesChineseElementPlusLocale,
  testCloseSettingsDraftDuringWaitStaysAndKeepsDraft,
  testCloseSettingsPreviewDuringWaitStays,
  testCloseSettingsDraftAfterFailedWaitStays,
  testCloseSettingsDraftDuringWaitAfterReplacementStays,
  testCloseSettingsDraftDuringWaitTimeoutStays,
  testExportPendingKeepsMutexUntilExplicitReconciliation,
  testExportUnknownRequiresExplicitFileCheck,
  testExportPendingOnlyAllowsReadOnlyQueries,
  testExportUnconfirmedOnlyRequeries,
  testExportScopeChangeDuringGenerationRestoresControls,
  testExportLostBridgeReplyKeepsMutex,
  testExportNormalRequestHasNoAckAndReachesHostOnce,
  testExportTerminalResultsReleaseMutex,
  testExportLateQueryFromOldOperationNeverTouchesNewPending,
  testExportSameOperationOutOfOrderNeverRollsBack,
  testExportQueryFailureKeepsPendingAndNeverUnlocks,
  testExportTerminalRetryBindsToTheNewOperation,
  testExportRetiredQueryLoadingNeverBlocksNewOperation,
  testExportRetiredQueryFailureNeverTouchesNewOperation,
]

for (const test of tests) {
  console.log(`- ${test.name}`)
  await test()
}

console.log(`OK ${passed} D1 component async regression checks`)
