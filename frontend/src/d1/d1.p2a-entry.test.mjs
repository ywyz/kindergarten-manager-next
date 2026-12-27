/**
 * P2a entry / runtime negative regressions (F2 revision).
 *
 * The SAME App.vue is compiled from its real SFC and mounted through its real
 * script setup + onMounted with the REAL runtime.ts / client.ts / bridge.ts /
 * leave.ts / backupMaintenance.ts modules.  Only 'vue' lifecycle capture,
 * element-plus and the fetch/window boundary are controlled, so the tests
 * exercise real behaviour (not source-text assertions):
 *
 *  - browser (web runtime) real mount without any pywebview bridge
 *  - fake bridge / URL / local storage never consulted; identity only from
 *    the same-origin session boundary response (validated strictly)
 *  - unauthenticated / rejected / revoked / unknown / invalid boundary answers
 *  - G3: PA input marker -> revoked (unverified: identity/input NOT rendered,
 *    input rejected) -> PB (own empty scope) -> PA again (input restored)
 *  - isolation by full identity + date + generations, collision-free key
 *    (date change, same-name site, separator-collision tuples, out-of-order)
 *  - web origin gate (https or http loopback only) and redirect refusal
 *  - web: no desktop hooks (__d1App, close-choice, keydown listener, autosave)
 *  - desktop: loopback-only entry, missing launch token refused, late
 *    response after a session epoch change discarded (client epoch guard)
 *  - close-failure outcome resolution and authoritative close cancel keep the
 *    in-flight save result (recoverable), never run the cancelled action
 *
 * Run with:  node src/d1/d1.p2a-entry.test.mjs
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import vm from 'node:vm'
import { fileURLToPath } from 'node:url'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import ts from 'typescript'
import * as vue from 'vue'
import { renderToString } from 'vue/server-renderer'

const d1Dir = path.dirname(fileURLToPath(import.meta.url))
const appFile = path.join(d1Dir, 'App.vue')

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

async function waitUntil(pred, label, tries = 400) {
  for (let i = 0; i < tries; i++) {
    if (pred()) return
    await new Promise((resolve) => setTimeout(resolve, 5))
  }
  throw new Error(`timeout waiting for ${label}`)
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

const IDENTITY_A = {
  site: 'S1',
  kindergarten: '甲园',
  teacher: 'A',
  class_id: '101',
  profile_id: 'PA',
  device: 'W1',
  session_generation: 7,
  editor_generation: 3,
  date: '2026-10-19',
}

function sessionOk(identity = IDENTITY_A) {
  return {
    status: 200,
    body: { authenticated: true, boundary: 'synthetic-web', identity },
  }
}

function sessionError(status, code) {
  return { status, body: { authenticated: false, error: { code, message: code } } }
}

function jsonResponse(spec) {
  if (spec === 'network-error') return Promise.reject(new Error('offline'))
  const status = spec.status
  const body = spec.body
  const response = {
    ok: status >= 200 && status < 300,
    status,
    json: spec.rawJsonError
      ? () => Promise.reject(new SyntaxError('bad json'))
      : () => Promise.resolve(body),
    blob: () => Promise.resolve(new Blob([])),
    headers: { get: () => '' },
  }
  if (spec.extra && typeof spec.extra === 'object') Object.assign(response, spec.extra)
  return Promise.resolve(response)
}

class Harness {
  constructor({ fetchImpl } = {}) {
    this.fetchImpl = fetchImpl ?? (() => Promise.reject(new Error('no fetch')))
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
    this.pywebviewReads = 0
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
      TextDecoder,
      crypto: globalThis.crypto,
      window: windowProxy,
      location: harness.window.location,
      indexedDB: harness.indexedDB,
      document: harness.document,
      fetch: (...args) => harness.fetchImpl(...args),
    }
  }

  _require(spec, fromFile) {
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

  requireFrom(spec, fromFile = appFile) {
    this._currentFile = fromFile
    try {
      return this._require(spec, fromFile)
    } finally {
      this._currentFile = undefined
    }
  }

  loadSfc(relativePath) {
    const file = path.join(d1Dir, relativePath)
    const source = fs.readFileSync(file, 'utf8')
    const { descriptor } = parse(source, { filename: file })
    const compiled = compileScript(descriptor, { id: relativePath }).content
    return this._evaluate(compiled, file).default
  }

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

function installWeb(harness) {
  const runtime = harness.requireFrom('./runtime')
  runtime.installRuntime('web')
  return runtime
}

function armPywebviewTrap(harness) {
  const calls = []
  const api = new Proxy(
    {},
    {
      get: (_, key) => {
        calls.push(String(key))
        if (key === 'get_bootstrap') {
          return () => {
            throw new Error('web mode must never call the host bootstrap')
          }
        }
        return undefined
      },
    },
  )
  Object.defineProperty(harness.window, 'pywebview', {
    configurable: true,
    get() {
      harness.pywebviewReads += 1
      return { api }
    },
  })
  return calls
}

function armStorageTrap(harness, delegate) {
  const counters = { get: 0, set: 0 }
  for (const name of ['localStorage', 'sessionStorage']) {
    Object.defineProperty(harness.window, name, {
      configurable: true,
      get() {
        counters.get += 1
        if (delegate) return delegate
        return {
          getItem: () => {
            counters.get += 1
            return 'EVIL'
          },
          setItem: () => {
            counters.set += 1
          },
        }
      },
    })
  }
  return counters
}

/** Functional localStorage mock backed by a (shared) Map for recovery tests. */
function functionalStorage(backing = new Map()) {
  const store = {
    __backing: backing,
    getItem(k) {
      if (this !== store) throw new TypeError('Illegal invocation')
      return backing.has(k) ? backing.get(k) : null
    },
    setItem(k, v) {
      if (this !== store) throw new TypeError('Illegal invocation')
      backing.set(k, String(v))
    },
    removeItem(k) {
      if (this !== store) throw new TypeError('Illegal invocation')
      backing.delete(k)
    },
    key(i) {
      // Strict receiver check: Storage.prototype.key throws TypeError when
      // called detached, exactly like real Chrome localStorage.
      if (this !== store) throw new TypeError('Illegal invocation')
      return Array.from(backing.keys())[i] ?? null
    },
    get length() {
      if (this !== store) throw new TypeError('Illegal invocation')
      return backing.size
    },
  }
  return store
}

/**
 * In-process fake of the Web Locks API (per-name FIFO exclusive mutex) shared
 * between simulated tabs.  `hold(name)` acquires a lock manually and returns
 * the release function; `fail` = 'throw' | 'reject' simulates a blocked API.
 */
function fakeWebLocks() {
  const queues = new Map()
  function slot(name) {
    let s = queues.get(name)
    if (!s) {
      s = { busy: false, waiters: [] }
      queues.set(name, s)
    }
    return s
  }
  function release(name) {
    const s = slot(name)
    const next = s.waiters.shift()
    if (next) next()
    else s.busy = false
  }
  const api = {
    calls: 0,
    requests: [],
    fail: null,
    queued(name) {
      return queues.get(name)?.waiters.length ?? 0
    },
    hold(name) {
      const s = slot(name)
      if (s.busy) throw new Error('lock busy')
      s.busy = true
      let done = false
      return () => {
        if (done) return
        done = true
        release(name)
      }
    },
    request(name, options, callback) {
      api.calls += 1
      const opt = options || {}
      api.requests.push({ name, mode: opt.mode, ifAvailable: opt.ifAvailable === true })
      if (api.fail === 'throw') throw new Error('locks unavailable')
      if (api.fail === 'reject') return Promise.reject(new Error('locks denied'))
      const s = slot(name)
      if (opt.ifAvailable && s.busy) {
        return Promise.resolve().then(() => callback(null))
      }
      const acquired = s.busy ? new Promise((res) => s.waiters.push(res)) : Promise.resolve()
      if (!s.busy) s.busy = true
      return acquired.then(async () => {
        try {
          return await callback({ name, mode: opt.mode || 'exclusive' })
        } finally {
          release(name)
        }
      })
    },
  }
  return api
}

function makeFetchLog() {
  const log = []
  const handler = (url, options = {}) => {
    const headers = (options && options.headers) || {}
    log.push({
      url: String(url),
      method: options.method || 'GET',
      mode: options.mode,
      redirect: options.redirect,
      headerNames: Object.keys(headers),
      body: options.body === undefined ? undefined : String(options.body),
    })
  }
  return { log, handler }
}

function webFetch(script, log) {
  let index = 0
  return (url, options) => {
    log.handler(url, options)
    const step = script[Math.min(index, script.length - 1)]
    index += 1
    if (typeof step === 'function') return step()
    return jsonResponse(step)
  }
}

async function mountWeb({ script, fetchImpl, location, localStorageMock, locks, indexedDB } = {}) {
  const harness = new Harness({ fetchImpl })
  harness.indexedDB = indexedDB
  harness.document = { body: {} }
  harness.addEventListenerCalls = []
  harness.removeEventListenerCalls = []
  harness.listeners = new Map()
  harness.window.addEventListener = (type, fn) => {
    harness.addEventListenerCalls.push(type)
    const arr = harness.listeners.get(type) || []
    arr.push(fn)
    harness.listeners.set(type, arr)
  }
  harness.window.removeEventListener = (type, fn) => {
    harness.removeEventListenerCalls.push(type)
    const arr = harness.listeners.get(type) || []
    const i = arr.indexOf(fn)
    if (i >= 0) arr.splice(i, 1)
  }
  if (location) harness.window.location = location
  // Web Locks injection: default = per-mount functional fake (single tab);
  // a shared object simulates several tabs; null = navigator absent;
  // {} / throwing / rejecting objects simulate an unavailable/failing API.
  if (locks === undefined) harness.window.navigator = { locks: fakeWebLocks() }
  else if (locks === null) harness.window.navigator = undefined
  else harness.window.navigator = { locks }
  const runtime = installWeb(harness)
  const pyCalls = armPywebviewTrap(harness)
  const storage = armStorageTrap(harness, localStorageMock)
  const log = makeFetchLog()
  if (fetchImpl === undefined) {
    harness.fetchImpl = webFetch(script ?? [sessionOk()], log)
  }
  const { state } = harness.setup('App.vue', {})
  harness.runMounted()
  return { harness, runtime, state, pyCalls, storage, log }
}

function typeDraft(state, value) {
  state.updateWebDraft({ target: { value } })
}

/** Fire one DOM window event against the handlers the component registered. */
function fireWindow(harness, type, event = {}) {
  for (const fn of [...(harness.listeners.get(type) || [])]) fn(event)
}

function beforeUnloadEvent() {
  return {
    prevented: 0,
    returnValue: undefined,
    preventDefault() {
      this.prevented += 1
    },
  }
}

// ---------------------------------------------------------------------------
// Template render of the SAME App.vue (compiled real template + live state)
// ---------------------------------------------------------------------------

function compileAppTemplate() {
  const source = fs.readFileSync(appFile, 'utf8')
  const parsed = parse(source, { filename: appFile })
  const descriptor = parsed.descriptor
  const script = compileScript(descriptor, { id: 'App.vue' })
  const template = compileTemplate({
    source: descriptor.template.content,
    filename: appFile,
    id: 'App.vue',
    compilerOptions: { mode: 'function', bindingMetadata: script.bindings },
  })
  assert.deepEqual(template.errors ?? [], [])
  // the existing desktop template expressions carry TS non-null assertions
  // (e.g. `context!`); strip TS syntax before evaluating the render function.
  const js = ts.transpileModule(template.code, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.None },
  }).outputText
  return new Function('Vue', js)(vue)
}

// Element Plus components used by the shared App.vue template; the SSR render
// registers explicit lightweight doubles so the real template compiles and
// renders without unresolved-component warnings (warnings are never hidden).
const SSR_DOUBLES = ['el-alert', 'el-button', 'el-card', 'el-dialog', 'el-result']

async function renderAppWithState(state) {
  const render = compileAppTemplate()
  const app = vue.createSSRApp({ setup: () => state, render })
  for (const name of SSR_DOUBLES) {
    app.component(name, {
      name,
      inheritAttrs: false,
      setup(_props, { attrs, slots }) {
        return () => vue.h('span', attrs, slots.default ? slots.default() : [])
      },
    })
  }
  return await renderToString(app)
}

// ---------------------------------------------------------------------------
// Web runtime tests
// ---------------------------------------------------------------------------

async function testWebNoBridgeRealMount() {
  const { state, harness, pyCalls, storage, log } = await mountWeb({ script: [sessionOk()] })
  await waitUntil(() => state.webState.value === 'ready', 'web ready')
  assert.equal(state.webRuntime, true)
  assert.equal(state.webIdentity.value.site, 'S1')
  assert.equal(state.webIdentity.value.kindergarten, '甲园')
  assert.equal(state.webIdentity.value.teacher, 'A')
  assert.equal(state.webIdentity.value.class_id, '101')
  assert.equal(state.webIdentity.value.profile_id, 'PA')
  assert.equal(state.webIdentity.value.device, 'W1')
  assert.equal(state.webIdentity.value.session_generation, 7)
  assert.equal(state.webIdentity.value.editor_generation, 3)
  assert.equal(state.webIdentity.value.date, '2026-10-19')
  // no pywebview bridge was ever read or called; no storage/identity probing
  assert.equal(harness.pywebviewReads, 0)
  assert.deepEqual(pyCalls, [])
  assert.equal(storage.get, 0)
  assert.equal(storage.set, 0)
  // exactly one same-origin boundary GET, with no local session token header
  assert.equal(log.log.length, 1)
  assert.equal(log.log[0].url, '/api/web/session')
  assert.equal(log.log[0].method, 'GET')
  assert.equal(log.log[0].mode, 'same-origin')
  assert.equal(log.log[0].redirect, 'error')
  assert.ok(!log.log[0].headerNames.includes('X-App-Session'))
  // no desktop hooks in web runtime (no __d1App / close-choice / keydown listener);
  // only the web-only leave/bfcache listeners plus the recovery storage watcher
  // (registered in round 4 for cross-tab external clear/replace protection) exist
  assert.equal(harness.window.__d1App, undefined)
  assert.equal(harness.window.__d1AppCloseChoice, undefined)
  assert.deepEqual(harness.addEventListenerCalls, ['beforeunload', 'pagehide', 'pageshow', 'storage'])
  assert.ok(!harness.addEventListenerCalls.includes('keydown'))
  // the SAME App.vue template renders the web workbench (real SSR render)
  const html = await renderAppWithState(state)
  assert.match(html, /data-d1="web-workbench"/)
  assert.match(html, /data-web-state="ready"/)
  assert.match(html, /data-web-session="7"/)
  assert.match(html, /data-web-field="site">S1</)
  assert.match(html, /data-web-field="profile_id">PA</)
  assert.match(html, /data-web-field="session_generation">7</)
  assert.match(html, /data-web-field="editor_generation">3</)
  assert.match(html, /data-web-field="date">2026-10-19</)
  assert.match(html, /data-d1="web-draft"/)
  assert.match(html, /data-d1="web-recheck"/)
  assert.doesNotMatch(html, /data-d1="left-rail"/)
  assert.doesNotMatch(html, /data-d1="theme-bar"/)
  ok('web: same App.vue mounts without bridge via same-origin boundary; no local header, no desktop hooks')
}

async function testWebFakeBridgeAndUrlIgnored() {
  const harness = new Harness()
  installWeb(harness)
  const pyCalls = armPywebviewTrap(harness)
  const storage = armStorageTrap(harness)
  harness.window.location = {
    href: 'http://127.0.0.1:5173/web.html?teacher=EVIL&profile_id=EVIL#session_generation=99',
    origin: 'http://127.0.0.1:5173',
    hostname: '127.0.0.1',
    protocol: 'http:',
    search: '?teacher=EVIL&profile_id=EVIL',
    hash: '#session_generation=99',
  }
  const log = makeFetchLog()
  harness.fetchImpl = webFetch([sessionOk()], log)
  const { state } = harness.setup('App.vue', {})
  harness.runMounted()
  await waitUntil(() => state.webState.value === 'ready', 'web ready under fake bridge')
  assert.equal(state.webIdentity.value.teacher, 'A')
  assert.equal(state.webIdentity.value.profile_id, 'PA')
  assert.equal(state.webIdentity.value.session_generation, 7)
  assert.equal(harness.pywebviewReads, 0)
  assert.deepEqual(pyCalls, [])
  assert.equal(storage.get, 0)
  assert.equal(storage.set, 0)
  ok('web: fake bridge trap, URL identity and local storage are never consulted')
}

async function testWebBoundaryRejections() {
  const cases = [
    [sessionError(401, 'WEB_SESSION_REQUIRED'), 'unauthenticated', 'WEB_SESSION_REQUIRED'],
    [sessionError(401, 'ANY-OTHER-CODE'), 'unauthenticated', 'WEB_SESSION_REQUIRED'],
    [sessionError(403, 'WEB_SESSION_REJECTED'), 'rejected', 'WEB_SESSION_REJECTED'],
    [sessionError(403, 'WEB_SESSION_REVOKED'), 'revoked', 'WEB_SESSION_REVOKED'],
    [sessionError(403, 'FORBIDDEN_ORIGIN'), 'rejected', 'WEB_SESSION_REJECTED'],
    [{ status: 403, body: { authenticated: false, error: { code: 'INJECT<b>X</b>', message: 'SECRET-TEXT' } } }, 'rejected', 'WEB_SESSION_REJECTED'],
    [sessionError(503, 'WEB_SESSION_UNKNOWN'), 'unknown', 'WEB_SESSION_UNKNOWN'],
    ['network-error', 'unknown', 'WEB_SESSION_UNKNOWN'],
    [{ status: 200, body: { authenticated: false } }, 'invalid', 'WEB_SESSION_INVALID'],
    [{ status: 200, body: { authenticated: true, identity: { ...IDENTITY_A, session_generation: 0 } } }, 'invalid', 'WEB_SESSION_INVALID'],
    [{ status: 200, body: { authenticated: true, identity: { ...IDENTITY_A, session_generation: 2 ** 53 } } }, 'invalid', 'WEB_SESSION_INVALID'],
    [{ status: 200, body: { authenticated: true, identity: { ...IDENTITY_A, editor_generation: 7.5 } } }, 'invalid', 'WEB_SESSION_INVALID'],
    [{ status: 200, body: { authenticated: true, identity: { ...IDENTITY_A, teacher: '' } } }, 'invalid', 'WEB_SESSION_INVALID'],
    [{ status: 200, body: { authenticated: true, identity: { ...IDENTITY_A, teacher: '   ' } } }, 'invalid', 'WEB_SESSION_INVALID'],
    [{ status: 200, body: { authenticated: true, identity: { ...IDENTITY_A, site: ' \t ' } } }, 'invalid', 'WEB_SESSION_INVALID'],
    [{ status: 200, body: { authenticated: true, identity: { ...IDENTITY_A, date: '19/10/2026' } } }, 'invalid', 'WEB_SESSION_INVALID'],
    [{ status: 200, body: { authenticated: true, identity: { ...IDENTITY_A, date: '2026-02-30' } } }, 'invalid', 'WEB_SESSION_INVALID'],
    [{ status: 200, body: { authenticated: true, identity: { ...IDENTITY_A, date: '2026-13-01' } } }, 'invalid', 'WEB_SESSION_INVALID'],
    [{ status: 200, body: { authenticated: true, identity: { ...IDENTITY_A, date: '2025-02-29' } } }, 'invalid', 'WEB_SESSION_INVALID'],
    [{ status: 200, rawJsonError: true }, 'invalid', 'WEB_SESSION_INVALID'],
    // redirects must never switch the identity
    [{ ...sessionOk(), extra: { redirected: true } }, 'invalid', 'WEB_SESSION_REDIRECTED'],
  ]
  for (const [answer, wantState, wantCode] of cases) {
    const { state, log, harness } = await mountWeb({ script: [answer] })
    await waitUntil(() => state.webState.value !== 'connecting', `web ${wantState}`)
    assert.equal(state.webState.value, wantState, `boundary answer -> ${wantState}`)
    assert.equal(state.webErrorCode.value, wantCode)
    assert.equal(state.webIdentity.value, null, 'no identity leaks from a rejected/invalid answer')
    assert.equal(log.log.length, 1)
    assert.equal(log.log[0].url, '/api/web/session')
    assert.equal(log.log[0].redirect, 'error')
    assert.ok(!log.log[0].headerNames.includes('X-App-Session'))
    assert.equal(harness.pywebviewReads, 0)
    // arbitrary server codes / messages / exception text never appear on screen
    const html = await renderAppWithState(state)
    assert.match(html, /data-d1="web-auth-error"/)
    assert.doesNotMatch(html, /INJECT|SECRET-TEXT|offline|ANY-OTHER-CODE|FORBIDDEN_ORIGIN|WEB_SESSION_REVOKED|WEB_SESSION_REQUIRED/)
    assert.doesNotMatch(html, /data-d1="web-draft"/)
  }
  ok('web: unauthenticated / rejected / revoked / unknown / invalid / redirect all refuse; raw codes/text never shown')
}

async function testWebUntrustedOriginRecheckZeroRequests() {
  const { state, log } = await mountWeb({
    script: [sessionOk()],
    location: { protocol: 'http:', hostname: 'evil.example', origin: 'http://evil.example' },
  })
  await waitUntil(() => state.webState.value !== 'connecting', 'untrusted origin refused')
  assert.equal(state.webState.value, 'rejected')
  assert.equal(state.webErrorCode.value, 'WEB_ORIGIN_UNTRUSTED')
  // clicking recheck on an untrusted origin must NOT bypass the origin gate
  await state.recheckWebSession()
  await state.recheckWebSession()
  assert.equal(state.webState.value, 'rejected')
  assert.equal(state.webErrorCode.value, 'WEB_ORIGIN_UNTRUSTED')
  assert.equal(log.log.length, 0, 'malicious origin recheck issues zero requests')
  ok('web: recheck goes through the same origin gate; untrusted origin stays at zero requests')
}

async function testWebPendingRecheckHidesIdentityAndDraft() {
  const gate = deferred()
  const script = [sessionOk(IDENTITY_A), () => gate.promise, sessionOk(IDENTITY_A)]
  const { state } = await mountWeb({ script })
  await waitUntil(() => state.webState.value === 'ready', 'PA ready')
  typeDraft(state, 'PA-pending-marker')
  const pending = state.recheckWebSession()
  // BEFORE the boundary answers: old identity and old draft are hidden at once
  assert.equal(state.webState.value, 'connecting')
  assert.equal(state.webIdentity.value, null)
  assert.equal(state.webDraft.value, '')
  let html = await renderAppWithState(state)
  assert.match(html, /data-web-state="connecting"/)
  assert.doesNotMatch(html, /PA-pending-marker/)
  assert.doesNotMatch(html, /data-d1="web-draft"/)
  assert.doesNotMatch(html, /data-web-field="profile_id"/)
  gate.resolve(await jsonResponse(sessionOk({ ...IDENTITY_A, profile_id: 'PB' })))
  await pending
  assert.equal(state.webState.value, 'ready')
  assert.equal(state.webIdentity.value.profile_id, 'PB')
  assert.equal(state.webDraft.value, '', 'the pending PA draft never shows for PB')
  html = await renderAppWithState(state)
  assert.doesNotMatch(html, /PA-pending-marker/)
  // back to PA through a confirmed recheck: its input is restored
  await state.recheckWebSession()
  assert.equal(state.webDraft.value, 'PA-pending-marker')
  ok('web: during an unconfirmed recheck the old identity/draft are hidden; only the same verified identity restores')
}

async function testWebLateRedirectOrErrorDiscarded() {
  const lateRedirect = deferred()
  const PA = sessionOk(IDENTITY_A)
  const PB = sessionOk({ ...IDENTITY_A, profile_id: 'PB', session_generation: 8 })
  // #1 PA ready; #2 old ticket held open (will answer LATE with a redirect);
  // #3 PB immediate
  const { state, log } = await mountWeb({ script: [PA, () => lateRedirect.promise, PB] })
  await waitUntil(() => state.webState.value === 'ready', 'PA ready')
  const old = state.recheckWebSession()
  const fresh = state.recheckWebSession()
  await fresh
  assert.equal(state.webIdentity.value.profile_id, 'PB')
  lateRedirect.resolve(await jsonResponse({ ...sessionOk(IDENTITY_A), extra: { redirected: true } }))
  await old
  assert.equal(state.webState.value, 'ready', 'late old redirect must not overwrite the newer verified state')
  assert.equal(state.webIdentity.value.profile_id, 'PB')
  // same for a late old error (revoked) arriving after a newer answer
  const lateError = deferred()
  const h = await mountWeb({ script: [PA, () => lateError.promise, PB] })
  await waitUntil(() => h.state.webState.value === 'ready', 'PA ready 2')
  const oldErr = h.state.recheckWebSession()
  const freshErr = h.state.recheckWebSession()
  await freshErr
  assert.equal(h.state.webIdentity.value.profile_id, 'PB')
  lateError.resolve(await jsonResponse(sessionError(403, 'WEB_SESSION_REVOKED')))
  await oldErr
  assert.equal(h.state.webState.value, 'ready', 'late old error must not overwrite the newer verified state')
  assert.equal(h.state.webIdentity.value.profile_id, 'PB')
  assert.equal(log.log.length, 3)
  ok('web: late old redirects/errors are discarded (ticket) and never overwrite the current verified state')
}

async function testWebRevokedLocksAndResumesInputs() {
  // G3 reproduction: PA input marker -> 403 revoked -> PB -> PA again.
  const PB = { ...IDENTITY_A, profile_id: 'PB' }
  const script = [
    sessionOk(IDENTITY_A),
    sessionError(403, 'WEB_SESSION_REVOKED'),
    sessionOk(PB),
    sessionOk(IDENTITY_A),
  ]
  const { state, log } = await mountWeb({ script })
  await waitUntil(() => state.webState.value === 'ready', 'PA ready')
  typeDraft(state, 'PA-visible')
  assert.equal(state.webDraft.value, 'PA-visible')
  let html = await renderAppWithState(state)
  assert.match(html, /PA-visible/)
  // revoked: identity/input are NOT rendered, and input is not accepted
  await state.recheckWebSession()
  assert.equal(state.webState.value, 'revoked')
  assert.equal(state.webErrorCode.value, 'WEB_SESSION_REVOKED')
  assert.equal(state.webIdentity.value, null)
  assert.equal(state.webDraft.value, '')
  html = await renderAppWithState(state)
  assert.match(html, /data-web-state="revoked"/)
  assert.match(html, /data-d1="web-auth-error"/)
  assert.doesNotMatch(html, /data-d1="web-draft"/)
  assert.doesNotMatch(html, /PA-visible/)
  assert.doesNotMatch(html, /data-web-field="profile_id"/)
  // input attempted while revoked is rejected (not stored, not shown)
  typeDraft(state, 'LOCKED-ATTEMPT')
  assert.equal(state.webDraft.value, '')
  await state.recheckWebSession() // PB: own scope, empty (never PA's marker)
  assert.equal(state.webState.value, 'ready')
  assert.equal(state.webIdentity.value.profile_id, 'PB')
  assert.equal(state.webDraft.value, '')
  html = await renderAppWithState(state)
  assert.match(html, /data-web-field="profile_id">PB</)
  assert.doesNotMatch(html, /PA-visible/)
  typeDraft(state, 'PB-visible')
  // back to PA (same verified identity): PA's unconfirmed input is restored
  await state.recheckWebSession()
  assert.equal(state.webState.value, 'ready')
  assert.equal(state.webIdentity.value.profile_id, 'PA')
  assert.equal(state.webDraft.value, 'PA-visible')
  html = await renderAppWithState(state)
  assert.match(html, /PA-visible/)
  assert.doesNotMatch(html, /PB-visible/)
  // and PB still has its own marker when returning there
  assert.equal(log.log.length, 4)
  ok('web: revoked hides/locks input; PB sees its own scope; returning to PA restores its input')
}

async function testWebIsolationKeys() {
  // 1) date change isolates even with the same identity/profile
  {
    const NEXT_DAY = { ...IDENTITY_A, date: '2026-10-20' }
    const { state } = await mountWeb({ script: [sessionOk(IDENTITY_A), sessionOk(NEXT_DAY), sessionOk(IDENTITY_A), sessionOk(NEXT_DAY)] })
    await waitUntil(() => state.webState.value === 'ready', 'day1 ready')
    typeDraft(state, 'day1-draft')
    await state.recheckWebSession()
    assert.equal(state.webIdentity.value.date, '2026-10-20')
    assert.equal(state.webDraft.value, '', 'different date must not share input')
    typeDraft(state, 'day2-draft')
    await state.recheckWebSession()
    assert.equal(state.webDraft.value, 'day1-draft', 'day1 restored')
    await state.recheckWebSession()
    assert.equal(state.webDraft.value, 'day2-draft', 'day2 restored')
  }
  // 2) same display names at another site/kindergarten stay isolated
  {
    const SAME_NAME_S2 = { ...IDENTITY_A, site: 'S2', kindergarten: '甲园', device: 'W2', session_generation: 1 }
    const { state } = await mountWeb({ script: [sessionOk(IDENTITY_A), sessionOk(SAME_NAME_S2), sessionOk(IDENTITY_A)] })
    await waitUntil(() => state.webState.value === 'ready', 'S1 ready')
    typeDraft(state, 'S1-draft')
    await state.recheckWebSession()
    assert.equal(state.webIdentity.value.site, 'S2')
    assert.equal(state.webDraft.value, '', 'same display name at S2 must not share S1 input')
    await state.recheckWebSession()
    assert.equal(state.webDraft.value, 'S1-draft')
  }
  // 3) separator-collision tuples: 'A|B'+'C' vs 'A'+'B|C' must not collide
  {
    const X = { ...IDENTITY_A, teacher: 'A|B', class_id: 'C' }
    const Y = { ...IDENTITY_A, teacher: 'A', class_id: 'B|C' }
    const { state } = await mountWeb({ script: [sessionOk(X), sessionOk(Y), sessionOk(X)] })
    await waitUntil(() => state.webState.value === 'ready', 'X ready')
    typeDraft(state, 'X-draft')
    await state.recheckWebSession()
    assert.equal(state.webIdentity.value.teacher, 'A')
    assert.equal(state.webDraft.value, '', "'|'-shaped tuples must not collide")
    typeDraft(state, 'Y-draft')
    await state.recheckWebSession()
    assert.equal(state.webDraft.value, 'X-draft')
  }
  // 4) both generations isolate
  {
    const GEN8 = { ...IDENTITY_A, session_generation: 8 }
    const ED4 = { ...IDENTITY_A, editor_generation: 4 }
    const { state } = await mountWeb({ script: [sessionOk(IDENTITY_A), sessionOk(GEN8), sessionOk(ED4), sessionOk(IDENTITY_A)] })
    await waitUntil(() => state.webState.value === 'ready', 'gen ready')
    typeDraft(state, 'base-draft')
    await state.recheckWebSession()
    assert.equal(state.webDraft.value, '', 'session generation change isolates')
    typeDraft(state, 'gen8-draft')
    await state.recheckWebSession()
    assert.equal(state.webIdentity.value.editor_generation, 4)
    assert.equal(state.webDraft.value, '', 'editor generation change isolates')
    await state.recheckWebSession()
    assert.equal(state.webDraft.value, 'base-draft', 'base context restored')
  }
  ok('web: date / same-name / separator-collision / generation scopes never share input')
}

async function testWebOutOfOrderAndDraft() {
  const first = sessionOk(IDENTITY_A)
  const late = deferred()
  const PB = { ...IDENTITY_A, profile_id: 'PB', session_generation: 8 }
  // #1 ready PA; #2 held open (OLD answer arrives late); #3 PB immediate
  const script = [first, () => late.promise, sessionOk(PB)]
  const { state, log } = await mountWeb({ script })
  await waitUntil(() => state.webState.value === 'ready', 'initial ready')
  typeDraft(state, 'PA-草稿')
  const p2 = state.recheckWebSession()
  const p3 = state.recheckWebSession()
  await p3
  assert.equal(state.webState.value, 'ready')
  assert.equal(state.webIdentity.value.profile_id, 'PB')
  assert.equal(state.webDraft.value, '', 'new context starts with its own scope')
  late.resolve(await jsonResponse(first))
  await p2
  assert.equal(state.webIdentity.value.profile_id, 'PB', 'late old-generation answer must not overwrite')
  assert.equal(state.webIdentity.value.session_generation, 8)
  assert.equal(state.webDraft.value, '')
  // out-of-order twice more: first request answers after the second
  const gate = deferred()
  const script2 = [
    () => gate.promise,
    sessionOk(IDENTITY_A),
  ]
  let index = 0
  state.recheckWebSession = state.recheckWebSession // keep reference shape
  // drive readWebSession order via a fresh harness for clarity
  const h = await mountWeb({ script: [sessionOk(PB), () => gate.promise, sessionOk(PB)] })
  await waitUntil(() => h.state.webState.value === 'ready', 'PB ready')
  const r1 = h.state.recheckWebSession()
  const r2 = h.state.recheckWebSession()
  // r2 resolves immediately with PB; r1 still pending
  await r2
  assert.equal(h.state.webIdentity.value.profile_id, 'PB')
  gate.resolve(await jsonResponse(sessionOk(IDENTITY_A)))
  await r1
  assert.equal(h.state.webIdentity.value.profile_id, 'PB', 'slow older ticket discarded after newer ticket applied')
  assert.equal(h.log.log.length, 3)
  assert.equal(log.log.length, 3)
  ok('web: out-of-order answers never overwrite (ticket) and drafts stay scoped')
}

async function testWebOriginAndRedirect() {
  // https anywhere is trusted; http loopback is trusted
  {
    const httpsMount = await mountWeb({
      script: [sessionOk()],
      location: { protocol: 'https:', hostname: 'kindergarten.example', origin: 'https://kindergarten.example' },
    })
    await waitUntil(() => httpsMount.state.webState.value === 'ready', 'https ready')
    const localMount = await mountWeb({
      script: [sessionOk()],
      location: { protocol: 'http:', hostname: '127.0.0.1', origin: 'http://127.0.0.1:5173' },
    })
    await waitUntil(() => localMount.state.webState.value === 'ready', 'http loopback ready')
  }
  // plain http to a non-loopback host / file: are refused without any fetch
  for (const location of [
    { protocol: 'http:', hostname: 'evil.example', origin: 'http://evil.example' },
    { protocol: 'file:', hostname: '', origin: 'null' },
    { protocol: 'ftp:', hostname: '127.0.0.1', origin: 'ftp://127.0.0.1' },
  ]) {
    const { state, log } = await mountWeb({ script: [sessionOk()], location })
    await waitUntil(() => state.webState.value !== 'connecting', 'origin refused')
    assert.equal(state.webState.value, 'rejected')
    assert.equal(state.webErrorCode.value, 'WEB_ORIGIN_UNTRUSTED')
    assert.equal(state.webIdentity.value, null)
    assert.equal(log.log.length, 0, 'untrusted origin must not even issue the boundary request')
  }
  // cross-origin response.url is refused even with a 200 JSON body
  {
    const { state } = await mountWeb({
      script: [{ ...sessionOk(), extra: { url: 'https://evil.example/api/web/session' } }],
      location: { protocol: 'http:', hostname: '127.0.0.1', origin: 'http://127.0.0.1:5173' },
    })
    await waitUntil(() => state.webState.value !== 'connecting', 'cross-origin refused')
    assert.equal(state.webState.value, 'invalid')
    assert.equal(state.webErrorCode.value, 'WEB_SESSION_CROSS_ORIGIN')
    assert.equal(state.webIdentity.value, null)
  }
  ok('web: origin gate allows only https or http loopback; redirect/cross-origin answers cannot set identity')
}

async function testWebNeverTouchesLocalApisOrChannels() {
  const script = [
    sessionOk(),
    sessionError(401, 'WEB_SESSION_REQUIRED'),
    sessionOk({ ...IDENTITY_A, profile_id: 'PB', session_generation: 8 }),
  ]
  const { state, log, runtime, harness, storage } = await mountWeb({ script })
  await waitUntil(() => state.webState.value === 'ready', 'ready')
  await state.recheckWebSession()
  assert.equal(state.webState.value, 'unauthenticated')
  await state.recheckWebSession()
  assert.equal(state.webState.value, 'ready')
  assert.equal(state.webIdentity.value.profile_id, 'PB')
  // every request in the whole web session went to the boundary path only
  assert.equal(log.log.length, 3)
  for (const entry of log.log) {
    assert.equal(entry.url, '/api/web/session')
    assert.equal(entry.method, 'GET')
    assert.equal(entry.mode, 'same-origin')
    assert.equal(entry.redirect, 'error')
    assert.ok(!entry.headerNames.includes('X-App-Session'))
    assert.ok(!entry.headerNames.includes('Cookie'))
  }
  assert.equal(storage.get, 0)
  assert.equal(storage.set, 0)
  // capabilities are all off in web runtime; the bridge door returns undefined without probing
  const caps = runtime.runtimeCapabilities()
  assert.equal(caps.bridge, false)
  assert.equal(caps.hostFiles, false)
  assert.equal(caps.update, false)
  assert.equal(caps.maintenance, false)
  assert.equal(caps.localApi, false)
  assert.equal(runtime.runtimeHost(), undefined)
  assert.equal(harness.pywebviewReads, 0)
  // the second pywebview reader (backupMaintenance webdav adapter) is blocked in web
  const bm = harness.requireFrom('./backupMaintenance')
  const webdav = bm.createWebdavHost()
  const config = await webdav.getWebdavConfig()
  assert.equal(config.available, false)
  assert.equal(harness.pywebviewReads, 0)
  // client session token is never set by the web runtime (no X-App-Session)
  const client = harness.requireFrom('./client')
  assert.equal(client.hasSessionToken(), false)
  assert.equal(client.getSessionEpoch(), 0)
  assert.equal(harness.window.__d1App, undefined)
  assert.equal(harness.window.__d1AppCloseChoice, undefined)
  // web runtime registers the leave/bfcache listeners AND the round-4 recovery
  // storage watcher — nothing else (no keydown, no desktop hooks)
  assert.deepEqual(harness.addEventListenerCalls, ['beforeunload', 'pagehide', 'pageshow', 'storage'])
  assert.ok(!harness.addEventListenerCalls.includes('keydown'))
  ok('web: only same-origin /api/web/session is requested; no local API, token, capability or desktop hooks')
}

async function testWebReopenAfterFailure() {
  // page "reopens": a fresh mount after a failed session reads the boundary again and shows the identity page (not an empty page)
  const failed = await mountWeb({ script: [sessionError(503, 'WEB_SESSION_UNKNOWN')] })
  await waitUntil(() => failed.state.webState.value === 'unknown', 'failed first mount')
  failed.harness.unmount()
  const reopened = await mountWeb({ script: [sessionOk()] })
  await waitUntil(() => reopened.state.webState.value === 'ready', 'reopened ready')
  assert.equal(reopened.state.webIdentity.value.profile_id, 'PA')
  assert.equal(reopened.state.webIdentity.value.session_generation, 7)
  const html = await renderAppWithState(reopened.state)
  assert.match(html, /data-web-state="ready"/)
  assert.match(html, /data-web-field="profile_id">PA</)
  assert.match(html, /data-web-field="date">2026-10-19</)
  assert.match(html, /data-d1="web-draft"/)
  // a reopened page starts a fresh in-memory scope (nothing persisted to browser storage)
  assert.equal(reopened.state.webDraft.value, '')
  assert.equal(reopened.storage.get, 0)
  assert.equal(reopened.storage.set, 0)
  ok('web: reopen re-reads boundary, recovers to the verified identity page, no storage persistence')
}

async function testWebLeaveGuardBlocksUnsafeUnload() {
  // no draft -> no interception; any draft (visible or hidden) -> beforeunload blocks;
  // clearing / unmounting disarms; desktop never registers beforeunload.
  const PA = sessionOk(IDENTITY_A)
  const PB = sessionOk({ ...IDENTITY_A, profile_id: 'PB' })
  const { harness, state, storage, log } = await mountWeb({ script: [PA, PB, PA] })
  await waitUntil(() => state.webState.value === 'ready', 'PA ready')
  const handlerCount = (harness.listeners.get('beforeunload') || []).length
  assert.equal(handlerCount, 1)
  let ev = beforeUnloadEvent()
  fireWindow(harness, 'beforeunload', ev)
  assert.equal(ev.prevented, 0, 'clean page does not intercept unload')
  // visible draft blocks
  typeDraft(state, 'PA-draft')
  ev = beforeUnloadEvent()
  fireWindow(harness, 'beforeunload', ev)
  assert.equal(ev.prevented, 1)
  assert.equal(ev.returnValue, '')
  // clearing the draft disarms
  typeDraft(state, '')
  ev = beforeUnloadEvent()
  fireWindow(harness, 'beforeunload', ev)
  assert.equal(ev.prevented, 0, 'cleared draft disarms the guard')
  // hidden identity (in-memory map) still blocks: PA draft -> switch to PB
  typeDraft(state, 'PA-hidden-keep')
  await state.recheckWebSession() // PB, own scope empty -> visible draft empty
  assert.equal(state.webIdentity.value.profile_id, 'PB')
  assert.equal(state.webDraft.value, '')
  ev = beforeUnloadEvent()
  fireWindow(harness, 'beforeunload', ev)
  assert.equal(ev.prevented, 1, 'hidden profile draft still blocks unsafe leaving')
  // PB draft + clear PB: still blocked because PA draft is hidden
  typeDraft(state, 'PB-draft')
  typeDraft(state, '')
  ev = beforeUnloadEvent()
  fireWindow(harness, 'beforeunload', ev)
  assert.equal(ev.prevented, 1)
  // back to PA: restored; clear it -> no unconfirmed input anywhere -> disarmed
  await state.recheckWebSession()
  assert.equal(state.webDraft.value, 'PA-hidden-keep')
  typeDraft(state, '')
  ev = beforeUnloadEvent()
  fireWindow(harness, 'beforeunload', ev)
  assert.equal(ev.prevented, 0, 'all drafts cleared -> safe to leave')
  // unmount removes the listeners (incl. the recovery storage watcher); the guard is gone
  harness.unmount()
  assert.deepEqual([...harness.removeEventListenerCalls].sort(), ['beforeunload', 'pagehide', 'pageshow', 'storage'])
  assert.equal((harness.listeners.get('beforeunload') || []).length, 0)
  assert.equal((harness.listeners.get('storage') || []).length, 0)
  ev = beforeUnloadEvent()
  fireWindow(harness, 'beforeunload', ev)
  assert.equal(ev.prevented, 0)
  // no storage was written during any of this; requests stayed boundary-only
  assert.equal(storage.get, 0)
  assert.equal(storage.set, 0)
  assert.ok(log.log.every((e) => e.url === '/api/web/session' && e.method === 'GET'))
  ok('web: beforeunload guards any unconfirmed draft (incl. hidden profiles); clear/unmount disarms; zero storage')
}

async function testWebDesktopNotAffectedByLeaveGuard() {
  const harness = new Harness()
  harness.addEventListenerCalls = []
  harness.removeEventListenerCalls = []
  harness.listeners = new Map()
  harness.window.addEventListener = (type, fn) => {
    harness.addEventListenerCalls.push(type)
    harness.listeners.set(type, [...(harness.listeners.get(type) || []), fn])
  }
  harness.window.removeEventListener = (type) => {
    harness.removeEventListenerCalls.push(type)
  }
  const host = desktopHost()
  harness.window.pywebview = { api: host.api }
  harness.window.location = { hostname: 'evil.example', protocol: 'https:' }
  const { state } = harness.setup('App.vue', {})
  harness.runMounted()
  await waitUntil(() => state.bootState.value === 'error', 'desktop refused early (no timers)')
  // desktop keeps its own keydown/capture listener only; never the web guard
  // (nor the web recovery storage watcher)
  assert.deepEqual(harness.addEventListenerCalls, ['keydown'])
  assert.ok(!harness.addEventListenerCalls.includes('beforeunload'))
  assert.ok(!harness.addEventListenerCalls.includes('pagehide'))
  assert.ok(!harness.addEventListenerCalls.includes('pageshow'))
  assert.ok(!harness.addEventListenerCalls.includes('storage'))
  harness.unmount()
  assert.ok(harness.removeEventListenerCalls.includes('keydown'))
  assert.ok(!harness.removeEventListenerCalls.includes('beforeunload'))
  assert.ok(!harness.removeEventListenerCalls.includes('storage'))
  ok('desktop: web leave/bfcache guard is never registered on the desktop runtime')
}

async function testWebPageHideAndPersistedPageshowReverify() {
  // A: pagehide hides identity+draft; an answer resolving while hidden is ignored;
  // persisted pageshow re-verifies the boundary before anything is shown again.
  const held = deferred()
  const scriptA = [sessionOk(IDENTITY_A), () => held.promise, sessionOk(IDENTITY_A)]
  const a = await mountWeb({ script: scriptA })
  await waitUntil(() => a.state.webState.value === 'ready', 'A ready')
  typeDraft(a.state, 'PA-secret')
  let html = await renderAppWithState(a.state)
  assert.match(html, /PA-secret/)
  const pending = a.state.recheckWebSession() // #2 held from before the hide
  fireWindow(a.harness, 'pagehide', { persisted: true })
  assert.equal(a.state.webState.value, 'connecting', 'pagehide hides the verified view at once')
  assert.equal(a.state.webIdentity.value, null)
  assert.equal(a.state.webDraft.value, '')
  html = await renderAppWithState(a.state)
  assert.match(html, /data-web-state="connecting"/)
  assert.doesNotMatch(html, /PA-secret/)
  assert.doesNotMatch(html, /data-d1="web-draft"/)
  assert.doesNotMatch(html, /data-web-field="profile_id"/)
  // old answer arrives while hidden: ignored (never paints identity/input)
  held.resolve(await jsonResponse(sessionOk(IDENTITY_A)))
  await pending
  assert.equal(a.state.webState.value, 'connecting', 'answer while hidden is ignored')
  assert.equal(a.state.webIdentity.value, null)
  assert.equal(a.state.webDraft.value, '')
  // persisted pageshow triggers a fresh same-origin verification
  assert.equal(a.log.log.length, 2)
  fireWindow(a.harness, 'pageshow', { persisted: true })
  await waitUntil(() => a.state.webState.value === 'ready', 'A re-verified after pageshow')
  assert.equal(a.log.log.length, 3, 'pageshow persisted issues exactly one fresh boundary GET')
  assert.equal(a.state.webIdentity.value.profile_id, 'PA')
  assert.equal(a.state.webDraft.value, 'PA-secret', 'same identity restored after re-verification')
  // non-persisted pageshow is a no-op (no extra request, no state change)
  fireWindow(a.harness, 'pageshow', { persisted: false })
  await new Promise((r) => setTimeout(r, 10))
  assert.equal(a.log.log.length, 3)
  assert.equal(a.state.webDraft.value, 'PA-secret')
  assert.equal(a.storage.get + a.storage.set, 0)

  // B: late OLD answer after pageshow re-verify must not overwrite the new verified state
  const late = deferred()
  const scriptB = [sessionOk(IDENTITY_A), () => late.promise, sessionOk({ ...IDENTITY_A, profile_id: 'PB' })]
  const b = await mountWeb({ script: scriptB })
  await waitUntil(() => b.state.webState.value === 'ready', 'B ready')
  typeDraft(b.state, 'PA-late')
  const oldRead = b.state.recheckWebSession() // #2 held (old ticket)
  fireWindow(b.harness, 'pagehide', { persisted: true })
  fireWindow(b.harness, 'pageshow', { persisted: true }) // #3 -> PB
  await waitUntil(() => b.state.webState.value === 'ready' && b.state.webIdentity.value?.profile_id === 'PB', 'B re-verified as PB')
  assert.equal(b.state.webDraft.value, '', 'PB sees only its own scope')
  late.resolve(await jsonResponse(sessionOk(IDENTITY_A))) // old PA answer arrives late
  await oldRead
  assert.equal(b.state.webIdentity.value.profile_id, 'PB', 'late pre-hide answer must not overwrite')
  assert.equal(b.state.webDraft.value, '')

  // C: persisted restore whose re-verify fails keeps identity/input hidden (map keeps them)
  const c = await mountWeb({ script: [sessionOk(IDENTITY_A), sessionError(503, 'WEB_SESSION_UNKNOWN'), sessionOk(IDENTITY_A)] })
  await waitUntil(() => c.state.webState.value === 'ready', 'C ready')
  typeDraft(c.state, 'PA-keep-through-fail')
  fireWindow(c.harness, 'pagehide', { persisted: true })
  fireWindow(c.harness, 'pageshow', { persisted: true })
  await waitUntil(() => c.state.webState.value === 'unknown', 'C re-verify failed')
  assert.equal(c.state.webIdentity.value, null)
  assert.equal(c.state.webDraft.value, '')
  html = await renderAppWithState(c.state)
  assert.doesNotMatch(html, /PA-keep-through-fail/)
  await c.state.recheckWebSession()
  assert.equal(c.state.webDraft.value, 'PA-keep-through-fail')
  ok('web: pagehide hides; hidden answers ignored; persisted pageshow re-verifies; late/pre-hide answers never leak')
}

async function testWebNoSideEffectsNoFakeSave() {
  const { state, log, storage, harness } = await mountWeb({ script: [sessionOk(IDENTITY_A), sessionOk(IDENTITY_A)] })
  await waitUntil(() => state.webState.value === 'ready', 'ready')
  // the visible notice: unsaved, force-exit/confirm-leave may lose input
  let html = await renderAppWithState(state)
  assert.match(html, /data-d1="web-loss-note"/)
  assert.match(html, /未保存/)
  assert.match(html, /强制退出/)
  assert.match(html, /确认离开/)
  assert.match(html, /可能丢失/)
  // no fake write/save success surface anywhere in the web workbench: the
  // ONLY save-related surface is the approved five-prompt status element,
  // which in this (no draft, sound) scenario reads 尚未保存 — never a success
  assert.doesNotMatch(html, /data-d1="(?!web-save-state)[a-z-]*save/)
  assert.match(html, /data-d1="web-save-state"/)
  assert.match(html, /data-save="unsaved"/)
  assert.match(html, /尚未保存/)
  assert.doesNotMatch(html, /data-save="(saved|staged|saving|unconfirmed)"/)
  // typing / clearing / pagehide / non-persisted pageshow cause ZERO network requests
  const before = log.log.length
  typeDraft(state, 'no-upload-marker')
  typeDraft(state, '')
  const ev = beforeUnloadEvent()
  fireWindow(harness, 'beforeunload', ev)
  fireWindow(harness, 'pagehide', { persisted: true })
  fireWindow(harness, 'pageshow', { persisted: false })
  await new Promise((r) => setTimeout(r, 10))
  assert.equal(log.log.length, before, 'local input actions must not issue requests')
  // every request ever issued is the same-origin boundary GET without local token headers
  for (const entry of log.log) {
    assert.equal(entry.url, '/api/web/session')
    assert.equal(entry.method, 'GET')
    assert.equal(entry.mode, 'same-origin')
    assert.equal(entry.redirect, 'error')
    assert.ok(!entry.headerNames.includes('X-App-Session'))
    assert.ok(!entry.headerNames.includes('Cookie'))
  }
  assert.equal(storage.get, 0)
  assert.equal(storage.set, 0)
  assert.equal(harness.pywebviewReads, 0)
  ok('web: notice shown; no fake write success; typing/leave hooks add zero requests or storage writes')
}

// ---------------------------------------------------------------------------
// P2.6 round 3: optional cold-open recovery (capability-gated)
// ---------------------------------------------------------------------------

const RKEY = 'rsl_testslot00000001'
const RKEY_B = 'rsl_testslot00000002'
const KEY_BYTES = Array.from({ length: 32 }, (_, i) => (i * 7 + 3) & 255)
const KEY_B64 = btoa(String.fromCharCode(...KEY_BYTES))
const KEY2_B64 = btoa(String.fromCharCode(...KEY_BYTES.map((b) => (b ^ 0x5a) & 255)))
const ORIGIN = 'http://127.0.0.1:5173'

function recoveryGrant(slot = RKEY, keyB64 = KEY_B64, extra = {}) {
  return { slot, key_b64: keyB64, alg: 'A256GCM', ...extra }
}

function sessionRecovery(identity = IDENTITY_A, grant = recoveryGrant()) {
  return {
    status: 200,
    body: { authenticated: true, boundary: 'synthetic-web', identity, recovery: grant },
  }
}

function opMatched(submission, slot = RKEY) {
  return {
    status: 201,
    body: {
      op_no: submission.op_no,
      baseline: submission.baseline,
      content_fp: submission.content_fp,
      status: 'matched',
      result_version: submission.baseline + 1,
      slot,
    },
  }
}

function opLookupMatched(submission) {
  return {
    status: 200,
    body: {
      op_no: submission.op_no,
      baseline: submission.baseline,
      content_fp: submission.content_fp,
      status: 'matched',
      result_version: submission.baseline + 1,
      slot: RKEY,
    },
  }
}

async function sha256Of(text) {
  const { createHash } = await import('node:crypto')
  return createHash('sha256').update(text, 'utf8').digest('hex')
}

function storageRaw(backing, slot = RKEY) {
  return backing.get(`kgm.p2a.recovery.v1.${slot}`) ?? null
}

/** Every stored recovery record key of a slot (base + suffixed rids). */
function recordKeys(backing, slot = RKEY) {
  const base = `kgm.p2a.recovery.v1.${slot}`
  return [...backing.keys()].filter((k) => k === base || k.startsWith(base + '.')).sort()
}

function recordRaw(backing, rid, slot = RKEY) {
  const base = `kgm.p2a.recovery.v1.${slot}`
  return backing.get(rid === '' ? base : `${base}.${rid}`) ?? null
}

async function mountRecovery({ script, backing = new Map(), location, locks } = {}) {
  return mountWeb({
    script,
    localStorageMock: functionalStorage(backing),
    location: location ?? { origin: ORIGIN, protocol: 'http:', hostname: '127.0.0.1' },
    locks,
  })
}

async function testWebRecoveryOffKeepsRound2() {
  // boundary present but no recovery field -> capability off, zero storage/extra requests
  const { state, storage, log } = await mountWeb({ script: [sessionOk()] })
  await waitUntil(() => state.webState.value === 'ready', 'ready')
  assert.equal(state.webRecovery.value, null)
  assert.equal(state.webSealState.value, 'off')
  assert.equal(log.log.length, 1)
  typeDraft(state, 'round2-draft')
  await new Promise((r) => setTimeout(r, 20))
  assert.equal(state.webSealState.value, 'off', 'no auto-seal without the capability')
  assert.equal(log.log.length, 1, 'no extra requests without the capability')
  assert.equal(storage.set, 0, 'no storage writes without the capability')
  const html = await renderAppWithState(state)
  assert.doesNotMatch(html, /data-d1="web-recovery"/)
  assert.doesNotMatch(html, /data-d1="web-seal-state"/)
  ok('recovery: absent field keeps round-2 behaviour (no UI, no storage, zero extra requests)')
}

async function testWebRecoveryAutoSealEnvelopeAndLeave() {
  const backing = new Map()
  const { state, harness } = await mountRecovery({ script: [sessionRecovery()], backing })
  await waitUntil(() => state.webState.value === 'ready', 'ready')
  assert.ok(state.webRecovery.value)
  assert.equal(state.webSealState.value, 'idle')
  // typing auto-seals asynchronously; before the seal the leave guard blocks
  typeDraft(state, 'PA-recovery-draft')
  let ev = beforeUnloadEvent()
  fireWindow(harness, 'beforeunload', ev)
  assert.equal(ev.prevented, 1, 'unsealed input blocks leaving')
  await state.webFlushSeal()
  assert.equal(state.webSealState.value, 'sealed')
  ev = beforeUnloadEvent()
  fireWindow(harness, 'beforeunload', ev)
  assert.equal(ev.prevented, 0, 'sealed (landed) input no longer blocks leaving')
  // the single per-slot envelope holds ONLY schema/iv/ct — nothing else
  const raw = storageRaw(backing)
  assert.ok(raw, 'envelope written under the slot key')
  const parsed = JSON.parse(raw)
  assert.deepEqual(Object.keys(parsed).sort(), ['ct_b64', 'iv_b64', 'schema'])
  assert.equal(parsed.schema, 1)
  assert.doesNotMatch(raw, /PA-recovery-draft/)
  // Structural guarantee: the envelope JSON has ONLY schema/iv_b64/ct_b64 keys
  // (checked above); the URL scheme char ':' cannot appear in base64, so an
  // origin leak would be visible here:
  assert.ok(!raw.includes('http://') && !raw.includes(KEY_B64), 'no origin URL and no raw key material persisted')
  assert.ok(!raw.includes(KEY_B64), 'the raw AES key is never persisted')
  // newer input re-seals; a late seal for older input never clobbers
  typeDraft(state, 'PA-recovery-draft-v2')
  await state.webFlushSeal()
  const raw2 = storageRaw(backing)
  assert.notEqual(raw2, raw)
  assert.doesNotMatch(raw2, /PA-recovery-draft(?!-v2)/)
  // clearing the draft verify-removes our own envelope (nothing left to
  // protect) and unblocks leaving again
  typeDraft(state, '')
  await state.webFlushSeal()
  ev = beforeUnloadEvent()
  fireWindow(harness, 'beforeunload', ev)
  assert.equal(ev.prevented, 0)
  ok('recovery: auto-seal lands observably; envelope stores only iv+ciphertext+schema; leave guard follows seal state')
}

async function testWebRecoverySubmitStrictAndUnknown() {
  const draft = 'H2-合成正文待核'
  const fp = await sha256Of(draft)
  // strict matched 201 (slot echo + expected baseline+1)
  {
    const backing = new Map()
    const script = [sessionRecovery(), opMatched({ op_no: 'O1', baseline: 1, content_fp: fp })]
    const { state, log, harness } = await mountRecovery({ script, backing })
    await waitUntil(() => state.webState.value === 'ready', 'ready')
    typeDraft(state, draft)
    state.webOpNoInput.value = 'O1'
    state.webBaselineInput.value = 1
    await state.webFlushSeal()
    assert.equal(state.webSealState.value, 'sealed')
    await state.submitWebPending()
    const post = log.log[1]
    assert.equal(post.url, '/api/web/pending-operations')
    assert.equal(post.method, 'POST')
    assert.equal(post.redirect, 'error')
    assert.ok(post.headerNames.includes('content-type'))
    assert.ok(!post.headerNames.includes('X-App-Session'))
    assert.ok(post.body.includes(`"slot":"${RKEY}"`))
    assert.ok(post.body.includes(`"content_fp":"${fp}"`))
    assert.ok(post.body.includes('"op_no":"O1"'))
    assert.ok(post.body.includes('"baseline":1'))
    assert.doesNotMatch(post.body, new RegExp(draft))
    assert.equal(state.webReceipt.value.status, 'matched')
    assert.equal(state.webReceipt.value.result_version, 2)
    assert.equal(state.webMatchedReceipt.value, true)
    assert.equal(state.webPendingUnsent.value, 0, 'matched same draft: nothing unsent')
    assert.equal(state.webPendingLost.value, 0, 'matched same draft: nothing pending-lost')
    const html = await renderAppWithState(state)
    assert.match(html, /data-d1="web-receipt"/)
    assert.match(html, /data-receipt-status="matched"/)
    assert.match(html, /合成回执：v2/)
    assert.doesNotMatch(html, /已同步|已保存到业务/)
    assert.ok(storageRaw(backing), 'matched keeps the sealed envelope: the receipt is fingerprint-only, the text has no server backup')
    let ev = beforeUnloadEvent()
    fireWindow(harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 0, 'a matched, still-sealed draft no longer blocks leaving')
    // a mistaken re-submit of the same draft + number must never re-send
    await state.submitWebPending()
    assert.equal(log.log.length, 2, 'the matched draft+number is never re-sent')
    // new input: unsent 1/0 again and the old matched state is cleared
    typeDraft(state, draft + '-v2')
    assert.equal(state.webPendingUnsent.value, 1)
    assert.equal(state.webPendingLost.value, 0)
    assert.equal(state.webMatchedReceipt.value, false, 'new input clears the old matched state')
    assert.equal(state.webReceipt.value, null, 'the stale matched receipt is cleared')
  }
  // unknown: transport lost — keep op_no + pending, never auto re-send
  {
    const backing = new Map()
    const script = [sessionRecovery(), 'network-error']
    const { state, log, harness } = await mountRecovery({ script, backing })
    await waitUntil(() => state.webState.value === 'ready', 'ready')
    typeDraft(state, draft)
    state.webOpNoInput.value = 'O1'
    state.webBaselineInput.value = 1
    await state.webFlushSeal()
    await state.submitWebPending()
    assert.equal(state.webSubmittedOp.value.op_no, 'O1')
    assert.equal(state.webPendingLost.value, 1)
    assert.equal(state.webReceipt.value.status, 'unknown')
    await new Promise((r) => setTimeout(r, 30))
    assert.equal(log.log.length, 2, 'unknown is never auto re-sent')
    assert.ok(storageRaw(backing), 'sealed pending kept for cold open')
    let ev = beforeUnloadEvent()
    fireWindow(harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 1, 'pending unknown blocks leaving')
  }
  // malformed 201 (wrong slot echo / wrong result_version) is NOT a receipt
  for (const bad of [
    { ...opMatched({ op_no: 'O1', baseline: 1, content_fp: fp }), body: { ...opMatched({ op_no: 'O1', baseline: 1, content_fp: fp }).body, slot: RKEY_B } },
    { ...opMatched({ op_no: 'O1', baseline: 1, content_fp: fp }), body: { ...opMatched({ op_no: 'O1', baseline: 1, content_fp: fp }).body, result_version: 9 } },
    { ...opMatched({ op_no: 'O1', baseline: 1, content_fp: fp }), body: { ...opMatched({ op_no: 'O1', baseline: 1, content_fp: fp }).body, content_fp: 'f'.repeat(64) } },
  ]) {
    const script = [sessionRecovery(), bad]
    const { state } = await mountRecovery({ script, backing: new Map() })
    await waitUntil(() => state.webState.value === 'ready', 'ready')
    typeDraft(state, draft)
    state.webOpNoInput.value = 'O1'
    state.webBaselineInput.value = 1
    await state.webFlushSeal()
    await state.submitWebPending()
    assert.notEqual(state.webReceipt.value?.status, 'matched', 'a malformed echo is never shown as a receipt')
    assert.equal(state.webSubmittedOp.value.op_no, 'O1', 'malformed echo keeps the pending op')
  }
  // invalid op_no never sends
  {
    const script = [sessionRecovery()]
    const { state, log } = await mountRecovery({ script, backing: new Map() })
    await waitUntil(() => state.webState.value === 'ready', 'ready')
    typeDraft(state, draft)
    state.webOpNoInput.value = 'O 1!'
    state.webBaselineInput.value = 1
    await state.webFlushSeal()
    await state.submitWebPending()
    assert.equal(log.log.length, 1, 'invalid op_no issues no POST')
  }
  ok('recovery: strict matched receipt (slot/baseline+1/fp echo) resolves; unknown keeps op_no, never re-sends')
}

async function testWebRecoveryColdOpenRestoreAndLookup() {
  const draft = 'PA-cold-marker'
  const fp = await sha256Of(draft)
  // tab 1: seal an unsent draft (empty op_no)
  const backing = new Map()
  {
    const script = [sessionRecovery()]
    const first = await mountRecovery({ script, backing })
    await waitUntil(() => first.state.webState.value === 'ready', 'first ready')
    typeDraft(first.state, draft)
    await first.state.webFlushSeal()
    assert.ok(storageRaw(backing))
  }
  // cold open (new process, same user dir): auto-restore WITHOUT any lookup
  {
    const script = [sessionRecovery()]
    const cold = await mountRecovery({ script, backing })
    await waitUntil(() => cold.state.webDraft.value === draft, 'cold restore')
    assert.equal(cold.state.webSealState.value, 'sealed')
    assert.equal(cold.log.log.length, 1, 'unsent restore issues zero receipt queries')
    assert.equal(cold.state.webSubmittedOp.value, null)
    let ev = beforeUnloadEvent()
    fireWindow(cold.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 0)
  }
  // lost answer: submit unknown, cold open restores AND looks up by op_no once
  const backing2 = new Map()
  const sub = { op_no: 'O1', baseline: 1, content_fp: fp }
  {
    const script = [sessionRecovery(), 'network-error']
    const first = await mountRecovery({ script, backing: backing2 })
    await waitUntil(() => first.state.webState.value === 'ready', 'ready')
    typeDraft(first.state, draft)
    first.state.webOpNoInput.value = 'O1'
    first.state.webBaselineInput.value = 1
    await first.state.webFlushSeal()
    await first.state.submitWebPending()
    assert.equal(first.state.webSubmittedOp.value.op_no, 'O1')
  }
  {
    const script = [sessionRecovery(), opLookupMatched(sub)]
    const cold = await mountRecovery({ script, backing: backing2 })
    await waitUntil(() => cold.state.webDraft.value === draft, 'cold restore 2')
    await waitUntil(() => cold.state.webReceipt.value?.status === 'matched', 'lookup matched')
    const lookup = cold.log.log[1]
    assert.equal(lookup.url, '/api/web/pending-operations/O1')
    assert.equal(lookup.method, 'GET')
    assert.ok(lookup.headerNames.includes('x-recovery-slot'))
    assert.equal(lookup.redirect, 'error')
    assert.ok(!lookup.headerNames.includes('X-App-Session'))
    assert.equal(cold.state.webReceipt.value.result_version, 2)
    assert.equal(cold.state.webSubmittedOp.value, null)
    assert.ok(storageRaw(backing2), 'matched lookup keeps the sealed envelope (fingerprint-only receipt, text stays protected)')
  }
  // lookup unknown: keep pending, no re-send, still blocked
  {
    const backing3 = new Map()
    const s1 = await mountRecovery({ script: [sessionRecovery(), 'network-error'], backing: backing3 })
    await waitUntil(() => s1.state.webState.value === 'ready', 'ready')
    typeDraft(s1.state, draft)
    s1.state.webOpNoInput.value = 'O1'
    s1.state.webBaselineInput.value = 1
    await s1.state.webFlushSeal()
    await s1.state.submitWebPending()
    const cold = await mountRecovery({ script: [sessionRecovery(), { status: 200, body: { status: 'unknown' } }], backing: backing3 })
    await waitUntil(() => cold.state.webDraft.value === draft, 'restore 3')
    await waitUntil(() => cold.state.webReceipt.value?.status === 'unknown', 'lookup unknown')
    await new Promise((r) => setTimeout(r, 20))
    assert.equal(cold.log.log.length, 2, 'unknown lookup is not re-sent')
    assert.equal(cold.state.webSubmittedOp.value.op_no, 'O1')
    let ev = beforeUnloadEvent()
    fireWindow(cold.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 1)
    // manual lookup button resolves it later (matched) without any POST
    const before = cold.log.log.length
    cold.state.webSubmittedOp.value = sub
    await cold.state.lookupWebLostAnswer()
    assert.equal(cold.log.log.length, before + 1)
    assert.equal(cold.log.log[cold.log.log.length - 1].method, 'GET')
  }
  // not_found: a 404 alone cannot prove the POST never arrived — the ORIGINAL
  // number stays pending (原号待核), GET-only, never re-sent
  {
    const backing4 = new Map()
    const s1 = await mountRecovery({ script: [sessionRecovery(), 'network-error'], backing: backing4 })
    await waitUntil(() => s1.state.webState.value === 'ready', 'ready')
    typeDraft(s1.state, draft)
    s1.state.webOpNoInput.value = 'O1'
    s1.state.webBaselineInput.value = 1
    await s1.state.webFlushSeal()
    await s1.state.submitWebPending()
    const cold = await mountRecovery({ script: [sessionRecovery(), { status: 404, body: { status: 'not_found' } }], backing: backing4 })
    await waitUntil(() => cold.state.webDraft.value === draft, 'restore 4')
    await waitUntil(() => cold.state.webReceipt.value?.status === 'not_found', 'not found')
    assert.equal(cold.state.webSubmittedOp.value.op_no, 'O1', '404 keeps the original number pending')
    assert.equal(cold.state.webPendingLost.value, 1)
    assert.equal(cold.state.webPendingUnsent.value, 0)
    assert.ok(storageRaw(backing4), 'the submitted record stays sealed')
    let ev = beforeUnloadEvent()
    fireWindow(cold.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 1, 'pending-not-found still blocks leaving')
    const before = cold.log.log.length
    await cold.state.lookupWebLostAnswer()
    assert.equal(cold.log.log.length, before + 1, 'the only allowed action is another GET')
    assert.equal(cold.log.log[cold.log.log.length - 1].method, 'GET')
    assert.equal(cold.state.webSubmittedOp.value.op_no, 'O1', 'still pending after the repeat GET')
  }
  ok('recovery: cold open auto-restores unsent text (no query); lost answers restore + one op_no lookup; unknown/not_found keep the original number pending, GET-only')
}

async function testWebRecoveryWrongKeyTamperSlotsTabs() {
  const draft = 'PA-secret-sealed'
  // wrong key (server rotated) for the SAME slot: reject, KEEP envelope, show nothing
  {
    const backing = new Map()
    const first = await mountRecovery({ script: [sessionRecovery()], backing })
    await waitUntil(() => first.state.webState.value === 'ready', 'first ready')
    typeDraft(first.state, draft)
    await first.state.webFlushSeal()
    const raw = storageRaw(backing)
    assert.ok(raw)
    const cold = await mountRecovery({
      script: [sessionRecovery(IDENTITY_A, recoveryGrant(RKEY, KEY2_B64))],
      backing,
    })
    await waitUntil(() => cold.state.webState.value === 'ready', 'cold ready')
    await waitUntil(() => cold.state.webRecoveryError.value === true, 'wrong key rejected')
    assert.equal(cold.state.webDraft.value, '', 'wrong key shows nothing')
    assert.equal(cold.state.webSealState.value, 'failed')
    assert.equal(storageRaw(backing), raw, 'rejected envelope is kept untouched')
    const html = await renderAppWithState(cold.state)
    assert.match(html, /data-d1="web-recovery-error"/)
    assert.doesNotMatch(html, new RegExp(draft))
  }
  // tampered ciphertext: same rejection path, original bytes kept as stored
  {
    const backing = new Map()
    const first = await mountRecovery({ script: [sessionRecovery()], backing })
    await waitUntil(() => first.state.webState.value === 'ready', 'ready')
    typeDraft(first.state, draft)
    await first.state.webFlushSeal()
    const raw = storageRaw(backing)
    const parsed = JSON.parse(raw)
    parsed.ct_b64 = parsed.ct_b64.slice(0, -2) + 'AA'
    const tampered = JSON.stringify(parsed)
    backing.set(`kgm.p2a.recovery.v1.${RKEY}`, tampered)
    const cold = await mountRecovery({ script: [sessionRecovery()], backing })
    await waitUntil(() => cold.state.webState.value === 'ready', 'cold ready 2')
    await waitUntil(() => cold.state.webRecoveryError.value === true, 'tamper rejected')
    assert.equal(storageRaw(backing), tampered, 'tampered envelope kept, never deleted or "repaired"')
  }
  // origin mismatch (AAD binds origin): reject on a different origin, keep envelope
  {
    const backing = new Map()
    const first = await mountRecovery({ script: [sessionRecovery()], backing })
    await waitUntil(() => first.state.webState.value === 'ready', 'ready')
    typeDraft(first.state, draft)
    await first.state.webFlushSeal()
    const raw = storageRaw(backing)
    const cold = await mountRecovery({
      script: [sessionRecovery()],
      backing,
      location: { origin: 'http://localhost:9999', protocol: 'http:', hostname: 'localhost' },
    })
    await waitUntil(() => cold.state.webState.value === 'ready', 'cold ready 3')
    await waitUntil(() => cold.state.webRecoveryError.value === true, 'origin mismatch rejected')
    assert.equal(storageRaw(backing), raw)
  }
  // different identity/slot: the other slot's envelope is never touched
  {
    const backing = new Map()
    const a = await mountRecovery({ script: [sessionRecovery()], backing })
    await waitUntil(() => a.state.webState.value === 'ready', 'A ready')
    typeDraft(a.state, 'A-draft')
    await a.state.webFlushSeal()
    const rawA = storageRaw(backing, RKEY)
    const PB = { ...IDENTITY_A, profile_id: 'PB' }
    const b = await mountRecovery({
      script: [sessionRecovery(PB, recoveryGrant(RKEY_B))],
      backing,
    })
    await waitUntil(() => b.state.webState.value === 'ready', 'B ready')
    typeDraft(b.state, 'B-draft')
    await b.state.webFlushSeal()
    assert.equal(storageRaw(backing, RKEY), rawA, "switching profiles never touches another slot's envelope")
    assert.ok(storageRaw(backing, RKEY_B))
    assert.equal(backing.size, 2)
  }
  // multi-tab / late write: a late seal with a stale expectation is refused
  {
    const backing = new Map()
    const tab1 = await mountRecovery({ script: [sessionRecovery()], backing })
    await waitUntil(() => tab1.state.webState.value === 'ready', 'tab1 ready')
    typeDraft(tab1.state, 'tab1-draft')
    await tab1.state.webFlushSeal()
    const raw1 = storageRaw(backing)
    const tab2 = await mountRecovery({ script: [sessionRecovery()], backing })
    await waitUntil(() => tab2.state.webState.value === 'ready', 'tab2 ready')
    // webEnvelopeObserved() only proves the RAW bytes were read: the decrypt
    // may still be in flight and the correct protection refuses to seal while
    // restoring, so typing there loses the keystroke ordering.  Wait until
    // tab2 has ACTUALLY restored the shared text and landed in 'sealed'.
    await waitUntil(
      () => tab2.state.webDraft.value === 'tab1-draft' && tab2.state.webSealState.value === 'sealed',
      'tab2 restored the shared envelope (sealed) before editing',
    )
    typeDraft(tab2.state, 'tab2-draft')
    await tab2.state.webFlushSeal()
    const raw2 = storageRaw(backing)
    assert.notEqual(raw2, raw1)
    // tab1 (stale expectation) tries a late seal: its own record was taken by
    // tab2 → the draft lands as a NEW INDEPENDENT record, never clobbering
    // tab2's newer envelope.
    typeDraft(tab1.state, 'tab1-draft-late')
    await tab1.state.webFlushSeal()
    assert.equal(tab1.state.webSealState.value, 'sealed', 'the stale writer lands as its own independent record')
    assert.equal(storageRaw(backing), raw2, 'late stale write never clobbers the newer envelope')
    assert.equal(recordKeys(backing).length, 2, 'both drafts are sealed as separate records')
    let ev = beforeUnloadEvent()
    fireWindow(tab1.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 0, 'tab1 edit is covered by its own record')
    const cold = await mountRecovery({ script: [sessionRecovery()], backing })
    await waitUntil(() => cold.state.webChooserDrafts.value.length === 2, 'cold open lists both stored drafts')
    assert.deepEqual(Array.from(cold.state.webChooserDrafts.value, (d) => d.draft).sort(), ['tab1-draft-late', 'tab2-draft'])
  }
  ok('recovery: wrong key/tamper/origin reject and KEEP the records; other slots untouched; late stale writes land as independent records')
}

async function testWebRecoverySubmitLandingDomainAndFailure() {
  const draft = 'PA-submit-marker'
  const fp = await sha256Of(draft)
  const sub = { op_no: 'O1', baseline: 1, content_fp: fp }

  // (a) mid-transport kill: the submitted=true seal LANDS before the POST
  // leaves; a cold reopen restores and queries by the original number.
  {
    const backing = new Map()
    const never = deferred()
    let postBody = ''
    let postSeen = false
    const fetchImpl = (url, options = {}) => {
      const entry = {
        url: String(url),
        method: options.method || 'GET',
        mode: options.mode,
        redirect: options.redirect,
        headerNames: Object.keys((options && options.headers) || {}),
        body: options.body === undefined ? undefined : String(options.body),
      }
      if (entry.url === '/api/web/session') {
        return jsonResponse(sessionRecovery())
      }
      // The POST may only leave AFTER the submitted=true record landed.
      assert.ok(storageRaw(backing), 'POST fires only after the submitted seal landed')
      postBody = entry.body
      postSeen = true
      return never.promise
    }
    const first = await mountWeb({
      fetchImpl,
      localStorageMock: functionalStorage(backing),
      location: { origin: ORIGIN, protocol: 'http:', hostname: '127.0.0.1' },
    })
    await waitUntil(() => first.state.webState.value === 'ready', 'ready')
    typeDraft(first.state, draft)
    first.state.webOpNoInput.value = 'O1'
    first.state.webBaselineInput.value = 1
    const sending = first.state.submitWebPending()
    await waitUntil(() => postSeen, 'POST left')
    assert.ok(postBody.includes(`"slot":"${RKEY}"`))
    assert.ok(postBody.includes(`"content_fp":"${fp}"`))
    assert.doesNotMatch(postBody, new RegExp(draft))
    assert.equal(first.state.webSubmittedOp.value.op_no, 'O1', 'pending op already recorded')
    // the process is killed mid-transport (pending promise never settles)
    first.harness.unmount()
    const cold = await mountRecovery({ script: [sessionRecovery(), opLookupMatched(sub)], backing })
    await waitUntil(() => cold.state.webDraft.value === draft, 'kill-restore')
    await waitUntil(() => cold.state.webReceipt.value?.status === 'matched', 'kill-lookup matched')
    assert.equal(cold.log.log[1].url, '/api/web/pending-operations/O1')
    assert.equal(cold.log.log[1].method, 'GET')
    assert.equal(cold.state.webSubmittedOp.value, null)
    void sending
  }

  // (b) double submit: exactly ONE POST leaves the page
  {
    const backing = new Map()
    let posts = 0
    const fetchImpl = (url, options = {}) => {
      if (String(url) === '/api/web/session') return jsonResponse(sessionRecovery())
      posts += 1
      return jsonResponse(opMatched(sub))
    }
    const page = await mountWeb({
      fetchImpl,
      localStorageMock: functionalStorage(backing),
      location: { origin: ORIGIN, protocol: 'http:', hostname: '127.0.0.1' },
    })
    await waitUntil(() => page.state.webState.value === 'ready', 'ready')
    typeDraft(page.state, draft)
    page.state.webOpNoInput.value = 'O1'
    page.state.webBaselineInput.value = 1
    const p1 = page.state.submitWebPending()
    const p2 = page.state.submitWebPending()
    await Promise.all([p1, p2])
    assert.equal(posts, 1, 'a double click still sends exactly one POST')
    assert.equal(page.state.webReceipt.value.status, 'matched')
    assert.equal(page.state.webMatchedReceipt.value, true)
    assert.equal(page.state.webPendingUnsent.value, 0)
    assert.equal(page.state.webPendingLost.value, 0)
    assert.ok(storageRaw(backing), 'the sealed envelope stays after the matched receipt (no server-side text backup)')
    // a mistaken re-submit after the matched receipt never leaves the page
    await page.state.submitWebPending()
    assert.equal(posts, 1, 'the matched draft+number is never re-sent')
    // new input returns to unsent 1/0 and clears the old matched state
    typeDraft(page.state, draft + '-edit')
    assert.equal(page.state.webPendingUnsent.value, 1)
    assert.equal(page.state.webPendingLost.value, 0)
    assert.equal(page.state.webMatchedReceipt.value, false, 'new input clears the old matched state')
    assert.equal(page.state.webReceipt.value, null)
  }

  // (c) pending immutability: draft edits are refused; inputs render disabled
  {
    const backing = new Map()
    const page = await mountRecovery({ script: [sessionRecovery(), 'network-error'], backing })
    await waitUntil(() => page.state.webState.value === 'ready', 'ready')
    typeDraft(page.state, draft)
    page.state.webOpNoInput.value = 'O1'
    page.state.webBaselineInput.value = 1
    await page.state.submitWebPending()
    assert.equal(page.state.webSubmittedOp.value.op_no, 'O1')
    typeDraft(page.state, 'EDIT-AFTER-PENDING')
    assert.equal(page.state.webDraft.value, draft, 'pending draft is immutable')
    const html = await renderAppWithState(page.state)
    assert.ok(html.includes('data-d1="web-op-no"') && html.includes('disabled'), 'op inputs disabled while pending')
    assert.ok(html.includes('data-d1="web-draft"') && html.includes('readonly'), 'draft readonly while pending')
  }

  // (d) GET receipts must echo the slot exactly (omitted/wrong -> never matched)
  for (const bad of [
    { status: 200, body: { ...opLookupMatched(sub).body, slot: undefined } },
    { status: 200, body: { ...opLookupMatched(sub).body, slot: RKEY_B } },
  ]) {
    const backing = new Map()
    const s1 = await mountRecovery({ script: [sessionRecovery(), 'network-error'], backing })
    await waitUntil(() => s1.state.webState.value === 'ready', 'ready')
    typeDraft(s1.state, draft)
    s1.state.webOpNoInput.value = 'O1'
    s1.state.webBaselineInput.value = 1
    await s1.state.submitWebPending()
    const cold = await mountRecovery({ script: [sessionRecovery(), bad], backing })
    await waitUntil(() => cold.state.webDraft.value === draft, 'restore')
    await waitUntil(() => cold.state.webReceipt.value?.status === 'unknown', 'slot-less/wrong-slot echo is no receipt')
    assert.equal(cold.state.webSubmittedOp.value.op_no, 'O1', 'pending kept')
    assert.equal(cold.log.log.filter((e) => e.method === 'POST').length, 0, 'reopen issues GET only')
  }

  // (e) domain switch clears the old pending/op state; returning restores it
  {
    const backing = new Map()
    const PB = { ...IDENTITY_A, profile_id: 'PB' }
    const script = [
      sessionRecovery(),
      'network-error',
      sessionRecovery(PB, recoveryGrant(RKEY_B)),
      sessionRecovery(),
      opLookupMatched(sub),
    ]
    const page = await mountRecovery({ script, backing })
    await waitUntil(() => page.state.webState.value === 'ready', 'A ready')
    typeDraft(page.state, draft)
    page.state.webOpNoInput.value = 'O1'
    page.state.webBaselineInput.value = 1
    await page.state.submitWebPending()
    assert.equal(page.state.webSubmittedOp.value.op_no, 'O1')
    await page.state.recheckWebSession() // -> PB
    await waitUntil(() => page.state.webIdentity.value?.profile_id === 'PB', 'PB ready')
    assert.equal(page.state.webOpNoInput.value, '', "PB never sees A's op number")
    assert.equal(page.state.webSubmittedOp.value, null)
    assert.equal(page.state.webReceipt.value, null)
    const htmlPB = await renderAppWithState(page.state)
    assert.doesNotMatch(htmlPB, /value="O1"/)
    await page.state.recheckWebSession() // -> back to A
    await waitUntil(() => page.state.webIdentity.value?.profile_id === 'PA', 'A back')
    await waitUntil(() => page.state.webReceipt.value?.status === 'matched', 'A pending restored + lookup')
    assert.equal(page.state.webReceipt.value.result_version, 2)
    assert.equal(page.state.webSubmittedOp.value, null)
    assert.equal(page.state.webPendingUnsent.value, 0)
    assert.equal(page.state.webPendingLost.value, 0)
    // session fetches are GETs too: split strictly by path, then totals.
    // Script: 3 sessions (boot + PB recheck + A recheck) + 1 lost POST + 1 lookup.
    assert.equal(page.log.log.filter((e) => e.method === 'GET' && e.url === '/api/web/session').length, 3, 'three session GETs (boot + both rechecks)')
    assert.equal(page.log.log.filter((e) => e.method === 'GET' && e.url === '/api/web/pending-operations/O1').length, 1, 'exactly one lookup by the original number')
    assert.equal(page.log.log.filter((e) => e.method === 'POST').length, 1, 'the domain switches never re-send')
    assert.equal(page.log.log.length, 5, 'no calls beyond the script (3 sessions + 1 POST + 1 lookup)')
    assert.ok(storageRaw(backing), 'the sealed text survives the domain switches')
  }

  // (f) storage read failure: fixed notice, keep input, never auto-overwrite
  {
    const backing = new Map()
    const first = await mountRecovery({ script: [sessionRecovery()], backing })
    await waitUntil(() => first.state.webState.value === 'ready', 'ready')
    typeDraft(first.state, 'PA-read-fail')
    await first.state.webFlushSeal()
    const raw = storageRaw(backing)
    assert.ok(raw)
    const broken = {
      getItem() { throw new Error('quota') },
      setItem() { throw new Error('quota') },
      removeItem() { throw new Error('quota') },
    }
    const cold = await mountWeb({
      script: [sessionRecovery()],
      localStorageMock: broken,
      location: { origin: ORIGIN, protocol: 'http:', hostname: '127.0.0.1' },
    })
    await waitUntil(() => cold.state.webState.value === 'ready', 'cold ready')
    await waitUntil(() => cold.state.webRecoveryError.value === true, 'read failure notice')
    assert.equal(cold.state.webSealState.value, 'failed')
    const html = await renderAppWithState(cold.state)
    assert.match(html, /data-d1="web-recovery-error"/)
    typeDraft(cold.state, 'TYPED-AFTER-READ-FAIL')
    await cold.state.webFlushSeal()
    assert.equal(cold.state.webSealState.value, 'failed', 'no seal lands on a failed read')
    assert.equal(storageRaw(backing), raw, 'the stored envelope is never overwritten')
    let ev = beforeUnloadEvent()
    fireWindow(cold.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 1, 'unlanded input keeps blocking leave')
  }

  // (g) the fixed notice matches the actual capability
  {
    const on = await mountRecovery({ script: [sessionRecovery()], backing: new Map() })
    await waitUntil(() => on.state.webState.value === 'ready', 'on ready')
    const htmlOn = await renderAppWithState(on.state)
    assert.match(htmlOn, /data-d1="web-loss-note"/)
    assert.doesNotMatch(htmlOn, /重开不会恢复/)
    assert.match(htmlOn, /密封/)
    const off = await mountWeb({ script: [sessionOk()] })
    await waitUntil(() => off.state.webState.value === 'ready', 'off ready')
    const htmlOff = await renderAppWithState(off.state)
    assert.match(htmlOff, /data-d1="web-loss-note"/)
    assert.match(htmlOff, /重开不会恢复/)
  }

  // (h) a pending auto-seal timer must never land in another domain
  {
    const backing = new Map()
    const script = [sessionRecovery(), sessionRecovery({ ...IDENTITY_A, profile_id: 'PB' }, recoveryGrant(RKEY_B))]
    const page = await mountRecovery({ script, backing })
    await waitUntil(() => page.state.webState.value === 'ready', 'A ready')
    typeDraft(page.state, 'PA-timer-domain') // schedules the 250ms auto-seal
    await page.state.recheckWebSession() // switch BEFORE the timer fires
    await waitUntil(() => page.state.webIdentity.value?.profile_id === 'PB', 'PB ready')
    await new Promise((r) => setTimeout(r, 400))
    assert.equal(storageRaw(backing, RKEY), null, "A's timer never wrote A's slot after the switch")
    assert.equal(page.state.webSealState.value, 'idle', "B's own slot stays idle")
  }

  // (i) lost → matched reopen → close → reopen AGAIN: the recovery fill must
  // never re-seal submitted=false — the second reopen still restores the
  // PENDING op and resolves it by the original number, GET-only, v2, 0/0,
  // sealed text kept, one lookup GET per reopen (plus that mount's single
  // session GET), zero POST.
  {
    const backing = new Map()
    const s1 = await mountRecovery({ script: [sessionRecovery(), 'network-error'], backing })
    await waitUntil(() => s1.state.webState.value === 'ready', 'ready')
    typeDraft(s1.state, draft)
    s1.state.webOpNoInput.value = 'O1'
    s1.state.webBaselineInput.value = 1
    await s1.state.webFlushSeal()
    await s1.state.submitWebPending()
    assert.equal(s1.state.webSubmittedOp.value.op_no, 'O1')
    const first = await mountRecovery({ script: [sessionRecovery(), opLookupMatched(sub)], backing })
    await waitUntil(() => first.state.webReceipt.value?.status === 'matched', 'first reopen matched')
    const keptRaw = storageRaw(backing)
    assert.ok(keptRaw, 'the submitted record is sealed after the matched reopen')
    assert.equal(first.log.log.filter((e) => e.method === 'GET' && e.url === '/api/web/session').length, 1, 'first reopen: one session GET')
    assert.equal(first.log.log.filter((e) => e.method === 'GET' && e.url === '/api/web/pending-operations/O1').length, 1, 'first reopen: exactly one lookup GET')
    assert.equal(first.log.log.length, 2, 'first reopen: 1 session + 1 lookup, nothing else')
    // the old watch-timer trap window: a matched reopen must schedule nothing
    await new Promise((r) => setTimeout(r, 400))
    assert.equal(first.log.log.length, 2, 'no auto queries after the matched reopen')
    assert.equal(storageRaw(backing), keptRaw, 'no re-seal rewrites the submitted record')
    first.harness.unmount()
    const second = await mountRecovery({ script: [sessionRecovery(), opLookupMatched(sub)], backing })
    await waitUntil(() => second.state.webReceipt.value?.status === 'matched', 'second reopen still matches by the original number')
    assert.equal(second.log.log[1].url, '/api/web/pending-operations/O1')
    assert.equal(second.log.log.filter((e) => e.method === 'GET' && e.url === '/api/web/session').length, 1, 'second reopen: one session GET')
    assert.equal(second.log.log.filter((e) => e.method === 'GET' && e.url === '/api/web/pending-operations/O1').length, 1, 'second reopen: one lookup GET (1+1+0)')
    assert.equal(second.log.log.filter((e) => e.method === 'POST').length, 0, 'reopen never re-sends')
    assert.equal(second.log.log.length, 2, 'second reopen: exactly 1 session + 1 lookup + 0 POST')
    assert.equal(second.state.webReceipt.value.result_version, 2)
    assert.equal(second.state.webPendingUnsent.value, 0)
    assert.equal(second.state.webPendingLost.value, 0)
    assert.ok(storageRaw(backing), 'the sealed text is still protected')
  }

  // (j) revoked → re-verify the same identity: the pending op returns with the
  // original number and resolves GET-only (no re-send, text kept).
  {
    const backing = new Map()
    const script = [
      sessionRecovery(),
      'network-error',
      sessionError(403, 'WEB_SESSION_REVOKED'),
      sessionRecovery(),
      opLookupMatched(sub),
    ]
    const page = await mountRecovery({ script, backing })
    await waitUntil(() => page.state.webState.value === 'ready', 'ready')
    typeDraft(page.state, draft)
    page.state.webOpNoInput.value = 'O1'
    page.state.webBaselineInput.value = 1
    await page.state.webFlushSeal()
    await page.state.submitWebPending()
    await page.state.recheckWebSession() // -> revoked
    await waitUntil(() => page.state.webState.value === 'revoked', 'revoked')
    assert.equal(page.state.webOpNoInput.value, '', 'revoked hides the original number')
    await page.state.recheckWebSession() // -> same identity again
    await waitUntil(() => page.state.webState.value === 'ready', 're-verified')
    await waitUntil(() => page.state.webReceipt.value?.status === 'matched', 'revoked→re-verify lookup matched')
    assert.equal(page.state.webReceipt.value.result_version, 2)
    assert.equal(page.state.webPendingUnsent.value, 0)
    assert.equal(page.state.webPendingLost.value, 0)
    // Script: 3 sessions (boot + revoked recheck + re-verify) + 1 lost POST + 1 lookup.
    assert.equal(page.log.log.filter((e) => e.method === 'GET' && e.url === '/api/web/session').length, 3, 'three session GETs (boot + revoked + re-verify)')
    assert.equal(page.log.log.filter((e) => e.method === 'GET' && e.url === '/api/web/pending-operations/O1').length, 1, 'exactly one lookup by the original number')
    assert.equal(page.log.log.filter((e) => e.method === 'POST').length, 1, 'exactly the one original POST')
    assert.equal(page.log.log.length, 5, 'no calls beyond the script (3 sessions + 1 POST + 1 lookup)')
    assert.ok(storageRaw(backing), 'the sealed text survives revoke + re-verify')
  }

  // (k) same-domain restore while the answer is still unknown: the pending op
  // comes back by the original number and the draft/inputs stay immutable.
  {
    const backing = new Map()
    const s1 = await mountRecovery({ script: [sessionRecovery(), 'network-error'], backing })
    await waitUntil(() => s1.state.webState.value === 'ready', 'ready')
    typeDraft(s1.state, draft)
    s1.state.webOpNoInput.value = 'O1'
    s1.state.webBaselineInput.value = 1
    await s1.state.webFlushSeal()
    await s1.state.submitWebPending()
    const neverGet = deferred()
    let gets = 0
    let posts = 0
    const fetchImpl = (url, options = {}) => {
      if (String(url) === '/api/web/session') return jsonResponse(sessionRecovery())
      if ((options.method || 'GET') === 'POST') {
        posts += 1
        return jsonResponse(opMatched(sub))
      }
      gets += 1
      return neverGet.promise
    }
    const cold = await mountWeb({
      fetchImpl,
      localStorageMock: functionalStorage(backing),
      location: { origin: ORIGIN, protocol: 'http:', hostname: '127.0.0.1' },
    })
    await waitUntil(() => cold.state.webDraft.value === draft, 'restore while unknown')
    await waitUntil(() => gets === 1, 'exactly one GET by the original number')
    assert.equal(posts, 0, 'the reopen never re-sends')
    assert.equal(cold.state.webSubmittedOp.value.op_no, 'O1', 'pending restored by the original number')
    typeDraft(cold.state, 'EDIT-WHILE-PENDING')
    assert.equal(cold.state.webDraft.value, draft, 'manual edits are refused while pending')
    const html = await renderAppWithState(cold.state)
    assert.ok(html.includes('data-d1="web-op-no"') && html.includes('disabled'), 'number input disabled while pending')
    cold.harness.unmount()
    void neverGet
  }
  ok('recovery: seal-then-send landing; single POST; pending immutable; GET slot echo; domain switch isolates; read-failure keeps envelope; matched reopens stay submitted (GET-only, no re-seal)')
}

async function testWebRecoveryCrossTabLocksAndStorage() {
  const draft = 'PA-submit-marker'
  const fp = await sha256Of(draft)
  const sub = { op_no: 'O1', baseline: 1, content_fp: fp }
  const slotKey = `kgm.p2a.recovery.v1.${RKEY}`
  const lockName = `kgm.p2a.recovery.lock.v1.${RKEY}`

  // (a) Web Locks unavailable in every form: fail closed — nothing is written,
  // the envelope is never marked sealed, input stays guarded, no POST.
  for (const mode of ['absent', 'nolocks', 'throw', 'reject']) {
    const backing = new Map()
    const locks = mode === 'absent'
      ? null
      : mode === 'nolocks'
        ? {}
        : {
            request() {
              if (mode === 'throw') throw new Error('locks unavailable')
              return Promise.reject(new Error('locks denied'))
            },
          }
    const page = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => page.state.webState.value === 'ready', `${mode} ready`)
    typeDraft(page.state, 'PA-nolock')
    await page.state.webFlushSeal()
    assert.equal(page.state.webSealState.value, 'failed', `${mode}: never sealed without the lock`)
    assert.equal(storageRaw(backing), null, `${mode}: nothing written`)
    let ev = beforeUnloadEvent()
    fireWindow(page.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 1, `${mode}: unlanded input keeps blocking leave`)
    page.state.webOpNoInput.value = 'O1'
    page.state.webBaselineInput.value = 1
    await page.state.submitWebPending()
    assert.equal(page.log.log.filter((e) => e.method === 'POST').length, 0, `${mode}: no POST without a landed seal`)
  }

  // (a2) capability off never requests a lock (zero storage too)
  {
    const backing = new Map()
    const locks = fakeWebLocks()
    const page = await mountWeb({
      script: [sessionOk()],
      localStorageMock: functionalStorage(backing),
      location: { origin: ORIGIN, protocol: 'http:', hostname: '127.0.0.1' },
      locks,
    })
    await waitUntil(() => page.state.webState.value === 'ready', 'off ready')
    typeDraft(page.state, 'round2-off')
    await new Promise((r) => setTimeout(r, 20))
    assert.equal(locks.calls, 0, 'capability off never touches Web Locks')
    assert.equal(backing.size, 0)
  }

  // (b) shared exclusive lock serialises the final compare-set: two tabs both
  // captured the same expected raw; only the first locker writes, the loser
  // conflicts and keeps its own input and leave guard.
  {
    const backing = new Map()
    const locks = fakeWebLocks()
    const seed = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => seed.state.webState.value === 'ready', 'seed ready')
    typeDraft(seed.state, 'shared-base')
    await seed.state.webFlushSeal()
    const raw1 = storageRaw(backing)
    assert.ok(raw1)
    seed.harness.unmount()
    const tabA = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    const tabB = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => tabA.state.webDraft.value === 'shared-base' && tabA.state.webSealState.value === 'sealed', 'A restored')
    await waitUntil(() => tabB.state.webDraft.value === 'shared-base' && tabB.state.webSealState.value === 'sealed', 'B restored')
    const release = locks.hold(lockName)
    typeDraft(tabA.state, 'A-new')
    typeDraft(tabB.state, 'B-new')
    const fa = tabA.state.webFlushSeal()
    const fb = tabB.state.webFlushSeal()
    await waitUntil(() => locks.queued(lockName) === 2, 'both editors queued on the shared lock')
    assert.equal(storageRaw(backing), raw1, 'nothing lands while the lock is held')
    release()
    await Promise.all([fa, fb])
    const raw2 = storageRaw(backing)
    assert.notEqual(raw2, raw1, 'exactly the first locker wrote the shared record')
    assert.equal(tabA.state.webSealState.value, 'sealed')
    assert.equal(tabB.state.webSealState.value, 'sealed', 'the stale-expected writer lands as its own independent record')
    assert.equal(tabA.state.webDraft.value, 'A-new')
    assert.equal(tabB.state.webDraft.value, 'B-new')
    let ev = beforeUnloadEvent()
    fireWindow(tabA.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 0, 'A landed on its own record')
    ev = beforeUnloadEvent()
    fireWindow(tabB.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 0, 'B landed on its own independent record')
    assert.equal(recordKeys(backing).length, 2, 'both drafts are sealed as independent records')
    // cold reopen: TWO stored drafts → the teacher chooses (never silently picked)
    const cold = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => cold.state.webChooserDrafts.value.length === 2, 'chooser lists both stored drafts')
    assert.deepEqual(Array.from(cold.state.webChooserDrafts.value, (d) => d.draft).sort(), ['A-new', 'B-new'])
    assert.equal(cold.state.webDraft.value, '', 'no draft silently adopted')
  }

  // (c) waiting for the lock while the identity switches: the in-lock
  // stillValid() abort gives 'stale' — the old slot is never written; the
  // unsealed edit is kept in memory and re-seals on returning to its own base.
  {
    const backing = new Map()
    const locks = fakeWebLocks()
    const seed = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => seed.state.webState.value === 'ready', 'ready')
    typeDraft(seed.state, 'shared-base')
    await seed.state.webFlushSeal()
    const raw1 = storageRaw(backing)
    const PB = { ...IDENTITY_A, profile_id: 'PB' }
    const script = [sessionRecovery(), sessionRecovery(PB, recoveryGrant(RKEY_B)), sessionRecovery()]
    const page = await mountRecovery({ script, backing, locks })
    await waitUntil(() => page.state.webDraft.value === 'shared-base' && page.state.webSealState.value === 'sealed', 'restored')
    const release = locks.hold(lockName)
    typeDraft(page.state, 'stale-edit')
    const pendingSeal = page.state.webFlushSeal()
    await waitUntil(() => locks.queued(lockName) === 1, 'seal queued before identity switch')
    await page.state.recheckWebSession() // -> PB while the seal waits for the lock
    await waitUntil(() => page.state.webIdentity.value?.profile_id === 'PB', 'PB ready')
    release()
    await pendingSeal
    assert.equal(storageRaw(backing, RKEY), raw1, 'the stale seal of A never wrote after switching')
    assert.equal(storageRaw(backing, RKEY_B), null, "PB's slot untouched")
    assert.equal(page.state.webSealState.value, 'idle', 'PB own slot idle')
    await page.state.recheckWebSession() // -> back to A
    await waitUntil(() => page.state.webIdentity.value?.profile_id === 'PA', 'A back')
    await waitUntil(() => page.state.webDraft.value === 'stale-edit', 'A keeps its unsealed edit after returning')
    await waitUntil(() => page.state.webSealState.value === 'sealed', 'own-base edit re-seals after returning')
    assert.notEqual(storageRaw(backing, RKEY), raw1, 'the returned own-base edit lands (nothing foreign present)')
  }

  // (c2) waiting for the lock while the session is revoked: same stale abort.
  {
    const backing = new Map()
    const locks = fakeWebLocks()
    const seed = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => seed.state.webState.value === 'ready', 'ready')
    typeDraft(seed.state, 'shared-base')
    await seed.state.webFlushSeal()
    const raw1 = storageRaw(backing)
    const page = await mountRecovery({
      script: [sessionRecovery(), sessionError(403, 'WEB_SESSION_REVOKED')],
      backing,
      locks,
    })
    await waitUntil(() => page.state.webDraft.value === 'shared-base' && page.state.webSealState.value === 'sealed', 'restored')
    const release = locks.hold(lockName)
    typeDraft(page.state, 'revoked-edit')
    const pendingSeal = page.state.webFlushSeal()
    await waitUntil(() => locks.queued(lockName) === 1, 'seal queued before revocation')
    await page.state.recheckWebSession() // -> revoked
    await waitUntil(() => page.state.webState.value === 'revoked', 'revoked')
    release()
    await pendingSeal
    assert.equal(storageRaw(backing, RKEY), raw1, 'the stale seal never wrote after revoke')
    assert.equal(page.state.webDraft.value, '', 'revoked view hides the draft')
  }

  // (d) storage event: another tab replaced the slot — the old page reacts at
  // once (conflict, guard armed, input kept) and never overwrites the newer
  // draft; a DELAYED event carrying an older value never misjudges our own
  // newer write (the handler re-reads the slot before acting).
  {
    const backing = new Map()
    const locks = fakeWebLocks()
    const A = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => A.state.webState.value === 'ready', 'A ready')
    typeDraft(A.state, 'A-old')
    await A.state.webFlushSeal()
    const rawA = storageRaw(backing)
    const B = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => B.state.webDraft.value === 'A-old' && B.state.webSealState.value === 'sealed', 'B restored')
    typeDraft(B.state, 'B-new')
    await B.state.webFlushSeal()
    const rawB = storageRaw(backing)
    assert.notEqual(rawB, rawA)
    // a delayed event with the OLD value must not touch B's own newer write
    fireWindow(B.harness, 'storage', { key: slotKey, newValue: rawA })
    assert.equal(B.state.webSealState.value, 'sealed', 'delayed old storage event does not misjudge our newer write')
    assert.equal(storageRaw(backing), rawB)
    // A's window receives the storage event of B's write
    fireWindow(A.harness, 'storage', { key: slotKey, newValue: rawB })
    assert.equal(A.state.webSealState.value, 'conflict', 'external replace conflicts the old page at once')
    let ev = beforeUnloadEvent()
    fireWindow(A.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 1, 'old page input is protected immediately')
    assert.equal(A.state.webDraft.value, 'A-old', 'old page keeps its own text')
    // A's own record was taken by B: its next save lands as a NEW INDEPENDENT
    // record; B's newer draft is never overwritten.
    typeDraft(A.state, 'A-old-2')
    await A.state.sealWebDraftNow()
    assert.equal(A.state.webSealState.value, 'sealed', 'the stale page lands its edit as an independent record')
    assert.equal(storageRaw(backing), rawB, 'the newer draft is never overwritten by the old page')
    assert.equal(A.state.webDraft.value, 'A-old-2', 'old page input kept')
    assert.equal(recordKeys(backing).length, 2, 'both drafts now have their own ciphertext')
    ev = beforeUnloadEvent()
    fireWindow(A.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 0, 'the independently landed edit is covered')
    // other-slot keys are ignored; storage.clear() trigger re-reads and finds
    // OUR record unchanged -> still sealed
    fireWindow(A.harness, 'storage', { key: `kgm.p2a.recovery.v1.${RKEY_B}`, newValue: 'EVIL' })
    assert.equal(A.state.webSealState.value, 'sealed')
    fireWindow(A.harness, 'storage', { key: null, newValue: null })
    assert.equal(storageRaw(backing), rawB)
    assert.equal(A.state.webSealState.value, 'sealed')
    // reopening: BOTH drafts are listed for an explicit teacher choice
    const cold = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => cold.state.webChooserDrafts.value.length === 2, 'reopen lists both drafts')
    assert.deepEqual(Array.from(cold.state.webChooserDrafts.value, (d) => d.draft).sort(), ['A-old-2', 'B-new'])
    // the winner (B) still owns the base record: its next edit still lands
    typeDraft(B.state, 'B-newer')
    await B.state.webFlushSeal()
    assert.equal(B.state.webSealState.value, 'sealed')
    const raw3 = storageRaw(backing)
    assert.notEqual(raw3, rawB)
  }

  // (e) storage event: another tab cleared the slot (empty draft verify-remove
  // under the lock) — the old page is immediately unlanded/protected, nothing
  // is auto-written back, and only a fresh manual input seals again.
  {
    const backing = new Map()
    const locks = fakeWebLocks()
    const A = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => A.state.webState.value === 'ready', 'A ready')
    typeDraft(A.state, 'A-clear-me')
    await A.state.webFlushSeal()
    assert.ok(storageRaw(backing))
    const B = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => B.state.webDraft.value === 'A-clear-me' && B.state.webSealState.value === 'sealed', 'B restored')
    typeDraft(B.state, '')
    await B.state.webFlushSeal()
    assert.equal(storageRaw(backing), null, 'empty draft verify-removes its own envelope under the lock')
    fireWindow(A.harness, 'storage', { key: slotKey, newValue: null })
    assert.equal(A.state.webSealState.value, 'failed', 'external clear leaves the old input unlanded')
    let ev = beforeUnloadEvent()
    fireWindow(A.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 1, 'old page input protected immediately after external clear')
    assert.equal(A.state.webDraft.value, 'A-clear-me', 'old page keeps its text')
    await new Promise((r) => setTimeout(r, 20))
    assert.equal(storageRaw(backing), null, 'nothing is auto-written back after the clear')
    typeDraft(A.state, 'A-fresh')
    await A.state.webFlushSeal()
    assert.equal(A.state.webSealState.value, 'sealed')
    const cold = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => cold.state.webDraft.value === 'A-fresh', 'reopen restores the fresh input')
  }

  // (f) re-verify with a FOREIGN newer draft in the slot and an older edit in
  // memory: conflict — no auto-seal overwrite, both inputs preserved.
  {
    const backing = new Map()
    const locks = fakeWebLocks()
    const A = await mountRecovery({ script: [sessionRecovery(), sessionRecovery()], backing, locks })
    await waitUntil(() => A.state.webState.value === 'ready', 'A ready')
    typeDraft(A.state, 'base')
    await A.state.webFlushSeal()
    const raw1 = storageRaw(backing)
    const B = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => B.state.webDraft.value === 'base' && B.state.webSealState.value === 'sealed', 'B restored')
    typeDraft(B.state, 'B-newer')
    await B.state.webFlushSeal()
    const raw2 = storageRaw(backing)
    assert.notEqual(raw2, raw1)
    typeDraft(A.state, 'A-older-edit')
    await A.state.recheckWebSession() // script #2: same identity again
    await waitUntil(() => A.state.webDraft.value === 'A-older-edit', 'A memory edit kept')
    await new Promise((r) => setTimeout(r, 400))
    assert.equal(storageRaw(backing), raw2, 'foreign newer draft is never overwritten by the older page')
    assert.equal(A.state.webSealState.value, 'conflict', 'foreign newer draft => conflict, no auto-seal')
    assert.equal(A.state.webDraft.value, 'A-older-edit', 'older edit preserved in memory')
    assert.equal(A.state.webRestoreOffered.value, true, 'sealed draft still offered')
    let ev = beforeUnloadEvent()
    fireWindow(A.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 1, 'older edit is guarded')
    await A.state.sealWebDraftNow()
    assert.equal(storageRaw(backing), raw2, 'no later seal attempt overwrites the newer draft either')
    assert.equal(A.state.webSealState.value, 'sealed', 'the older edit lands as its own independent record')
    const cold = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => cold.state.webChooserDrafts.value.length === 2, 'both drafts listed after reopen')
    assert.deepEqual(Array.from(cold.state.webChooserDrafts.value, (d) => d.draft).sort(), ['A-older-edit', 'B-newer'])
  }

  // (f2) an edit on top of OUR OWN sealed base still auto-seals after re-verify
  {
    const backing = new Map()
    const locks = fakeWebLocks()
    const A = await mountRecovery({ script: [sessionRecovery(), sessionRecovery()], backing, locks })
    await waitUntil(() => A.state.webState.value === 'ready', 'A ready')
    typeDraft(A.state, 'own-base')
    await A.state.webFlushSeal()
    const raw1 = storageRaw(backing)
    typeDraft(A.state, 'own-edit')
    await A.state.recheckWebSession() // before the 250ms timer
    await waitUntil(() => A.state.webDraft.value === 'own-edit', 'own edit kept')
    await waitUntil(() => A.state.webSealState.value === 'sealed', 'own-base edit auto-seals after re-verify')
    assert.notEqual(storageRaw(backing), raw1)
    assert.equal(A.state.webDraft.value, 'own-edit')
    let ev = beforeUnloadEvent()
    fireWindow(A.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 0, 'the re-sealed own edit is landed again')
  }

  // (g) a pending unknown op in a slot that another tab replaced: the original
  // number stays visible, the lookup is GET-only and never re-sends, the
  // foreign record is untouched, and a matched receipt does not lift the
  // leave guard while our text is not the sealed one.
  {
    const backing = new Map()
    const locks = fakeWebLocks()
    const script = [sessionRecovery(), 'network-error', opLookupMatched(sub)]
    const A = await mountRecovery({ script, backing, locks })
    await waitUntil(() => A.state.webState.value === 'ready', 'A ready')
    typeDraft(A.state, draft)
    A.state.webOpNoInput.value = 'O1'
    A.state.webBaselineInput.value = 1
    await A.state.webFlushSeal()
    await A.state.submitWebPending()
    assert.equal(A.state.webSubmittedOp.value.op_no, 'O1')
    assert.ok(storageRaw(backing))
    const foreign = JSON.stringify({ schema: 1, iv_b64: 'AAAAAAAAAAAAAAAA', ct_b64: 'BBBBBBBB' })
    backing.set(slotKey, foreign)
    fireWindow(A.harness, 'storage', { key: slotKey, newValue: foreign })
    assert.equal(A.state.webSealState.value, 'conflict')
    assert.equal(A.state.webSubmittedOp.value.op_no, 'O1', 'the pending original number stays visible')
    assert.equal(A.state.webPendingLost.value, 1)
    assert.equal(A.state.webPendingUnsent.value, 0)
    let ev = beforeUnloadEvent()
    fireWindow(A.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 1)
    await A.state.lookupWebLostAnswer()
    assert.equal(A.state.webReceipt.value?.status, 'matched')
    assert.equal(A.state.webReceipt.value.result_version, 2)
    assert.equal(A.state.webSubmittedOp.value, null)
    assert.equal(A.log.log.filter((e) => e.method === 'POST').length, 1, 'the lost-answer lookup never re-sends')
    assert.equal(A.log.log.filter((e) => e.method === 'GET' && e.url === '/api/web/pending-operations/O1').length, 1)
    assert.equal(A.log.log.filter((e) => e.method === 'GET' && e.url === '/api/web/session').length, 1)
    assert.equal(A.log.log.length, 3, 'exactly session + POST + one lookup GET')
    assert.equal(storageRaw(backing), foreign, 'the foreign record is neither overwritten nor removed')
    ev = beforeUnloadEvent()
    fireWindow(A.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 1, 'a matched receipt in a conflicted slot does not lift the leave guard')
  }

  // (h) switching to another identity and back keeps the UNSEALED draft and
  // its manual op-number/baseline (per-identity memory), never leaking them
  // to the other identity.
  {
    const backing = new Map()
    const locks = fakeWebLocks()
    const PB = { ...IDENTITY_A, profile_id: 'PB' }
    const script = [sessionRecovery(), sessionRecovery(PB, recoveryGrant(RKEY_B)), sessionRecovery()]
    const A = await mountRecovery({ script, backing, locks })
    await waitUntil(() => A.state.webState.value === 'ready', 'A ready')
    typeDraft(A.state, 'A-unsealed')
    A.state.updateWebOpNo({ target: { value: 'O1' } })
    A.state.updateWebBaseline({ target: { value: '3' } })
    await A.state.recheckWebSession() // -> PB before any seal lands
    await waitUntil(() => A.state.webIdentity.value?.profile_id === 'PB', 'PB ready')
    assert.equal(A.state.webDraft.value, '')
    assert.equal(A.state.webOpNoInput.value, '', "PB never sees A's op number")
    assert.equal(A.state.webBaselineInput.value, 1)
    await A.state.recheckWebSession() // -> back to A
    await waitUntil(() => A.state.webIdentity.value?.profile_id === 'PA', 'A back')
    await waitUntil(() => A.state.webDraft.value === 'A-unsealed', 'unsealed draft restored')
    assert.equal(A.state.webOpNoInput.value, 'O1', 'original op number preserved across identities')
    assert.equal(A.state.webBaselineInput.value, 3, 'baseline preserved across identities')
    let ev = beforeUnloadEvent()
    fireWindow(A.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 1, 'the unsealed draft is still guarded')
    assert.equal(storageRaw(backing), null, 'nothing sealed yet for A')
    typeDraft(A.state, 'A-unsealed') // fresh manual input arms the seal
    await A.state.webFlushSeal()
    assert.equal(A.state.webSealState.value, 'sealed')
    const cold = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => cold.state.webDraft.value === 'A-unsealed', 'cold restore')
    assert.equal(cold.state.webOpNoInput.value, 'O1')
    assert.equal(cold.state.webBaselineInput.value, 3)
  }

  // (i) a LATE direct POST matched resolves the operation, but the text is
  // claimed as protected ONLY when a live read shows the slot still holds OUR
  // OWN original submitted envelope bytes — a peer replace/clear is never
  // misread as protection, even when the storage event was never delivered.
  {
    const backing = new Map()
    const locks = fakeWebLocks()
    let resolvePost
    const postGate = new Promise((r) => { resolvePost = r })
    let postSeen = false
    const fetchImpl = (url, options = {}) => {
      if (String(url) === '/api/web/session') return jsonResponse(sessionRecovery())
      postSeen = true
      return postGate
    }
    const page = await mountWeb({
      fetchImpl,
      localStorageMock: functionalStorage(backing),
      location: { origin: ORIGIN, protocol: 'http:', hostname: '127.0.0.1' },
      locks,
    })
    await waitUntil(() => page.state.webState.value === 'ready', 'ready')
    typeDraft(page.state, draft)
    page.state.webOpNoInput.value = 'O1'
    page.state.webBaselineInput.value = 1
    await page.state.webFlushSeal()
    const sending = page.state.submitWebPending()
    await waitUntil(() => postSeen, 'POST in flight')
    const foreign = JSON.stringify({ schema: 1, iv_b64: 'AAAAAAAAAAAAAAAA', ct_b64: 'BBBBBBBB' })
    backing.set(slotKey, foreign) // peer replaced the slot; NO storage event fired
    resolvePost(jsonResponse(opMatched(sub)))
    await sending
    assert.equal(page.state.webReceipt.value?.status, 'matched', 'the operation result is still recorded')
    assert.equal(page.state.webReceipt.value.result_version, 2)
    assert.equal(page.state.webMatchedReceipt.value, true)
    assert.equal(page.state.webSubmittedOp.value, null)
    assert.equal(page.state.webPendingLost.value, 0)
    assert.notEqual(page.state.webSealState.value, 'sealed', 'a matched receipt never claims protection for a replaced slot')
    let ev = beforeUnloadEvent()
    fireWindow(page.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 1, 'the text is still guarded after the late matched')
    assert.equal(storageRaw(backing), foreign, 'the peer record is untouched')
    await page.state.sealWebDraftNow()
    assert.equal(storageRaw(backing), foreign, 'no follow-up seal overwrites the peer record either')
  }
  {
    // i2: the slot is cleared while the POST answer is in flight (event fired)
    const backing = new Map()
    const locks = fakeWebLocks()
    let resolvePost
    const postGate = new Promise((r) => { resolvePost = r })
    let postSeen = false
    const fetchImpl = (url, options = {}) => {
      if (String(url) === '/api/web/session') return jsonResponse(sessionRecovery())
      postSeen = true
      return postGate
    }
    const page = await mountWeb({
      fetchImpl,
      localStorageMock: functionalStorage(backing),
      location: { origin: ORIGIN, protocol: 'http:', hostname: '127.0.0.1' },
      locks,
    })
    await waitUntil(() => page.state.webState.value === 'ready', 'ready')
    typeDraft(page.state, draft)
    page.state.webOpNoInput.value = 'O1'
    page.state.webBaselineInput.value = 1
    await page.state.webFlushSeal()
    const sending = page.state.submitWebPending()
    await waitUntil(() => postSeen, 'POST in flight')
    backing.delete(slotKey)
    fireWindow(page.harness, 'storage', { key: slotKey, newValue: null })
    assert.equal(page.state.webSealState.value, 'failed')
    resolvePost(jsonResponse(opMatched(sub)))
    await sending
    assert.equal(page.state.webReceipt.value?.status, 'matched')
    assert.equal(page.state.webSealState.value, 'failed', 'a matched receipt after an external clear never claims protection')
    let ev = beforeUnloadEvent()
    fireWindow(page.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 1, 'the text is still guarded')
    assert.equal(storageRaw(backing), null, 'nothing is written back')
  }
  {
    // i3: a GET lookup matched AFTER an external clear must not claim either
    const backing = new Map()
    const locks = fakeWebLocks()
    const script = [sessionRecovery(), 'network-error', opLookupMatched(sub)]
    const page = await mountRecovery({ script, backing, locks })
    await waitUntil(() => page.state.webState.value === 'ready', 'ready')
    typeDraft(page.state, draft)
    page.state.webOpNoInput.value = 'O1'
    page.state.webBaselineInput.value = 1
    await page.state.webFlushSeal()
    await page.state.submitWebPending() // POST lost => pending unknown
    assert.equal(page.state.webSubmittedOp.value.op_no, 'O1')
    backing.delete(slotKey)
    fireWindow(page.harness, 'storage', { key: slotKey, newValue: null })
    assert.equal(page.state.webSealState.value, 'failed')
    await page.state.lookupWebLostAnswer()
    assert.equal(page.state.webReceipt.value?.status, 'matched')
    assert.equal(page.state.webReceipt.value.result_version, 2)
    assert.equal(page.state.webSubmittedOp.value, null)
    assert.equal(page.state.webSealState.value, 'failed', 'GET matched after an external clear never claims protection')
    let ev = beforeUnloadEvent()
    fireWindow(page.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 1, 'the draft stays guarded after the cleared-slot matched')
    assert.equal(storageRaw(backing), null)
    assert.equal(page.log.log.filter((e) => e.method === 'POST').length, 1, 'lookup never re-sends')
  }

  // (j) the leave guard verifies the ACTUAL slot bytes before leaving — for
  // the active AND background domains, without relying on storage events;
  // an unlanded number/baseline-only edit also blocks leaving.
  {
    const backing = new Map()
    const locks = fakeWebLocks()
    const PB = { ...IDENTITY_A, profile_id: 'PB' }
    const script = [sessionRecovery(), sessionRecovery(PB, recoveryGrant(RKEY_B)), sessionRecovery()]
    const page = await mountRecovery({ script, backing, locks })
    await waitUntil(() => page.state.webState.value === 'ready', 'A ready')
    typeDraft(page.state, 'A-live-check')
    await page.state.webFlushSeal()
    const rawA = storageRaw(backing, RKEY)
    await page.state.recheckWebSession() // -> PB: A's sealed draft becomes a background domain
    await waitUntil(() => page.state.webIdentity.value?.profile_id === 'PB', 'PB ready')
    let ev = beforeUnloadEvent()
    fireWindow(page.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 0, 'covered background draft does not block while its slot bytes are intact')
    // live check WITHOUT any storage event: replace A's slot bytes directly
    backing.set(`kgm.p2a.recovery.v1.${RKEY}`, rawA + ' ')
    ev = beforeUnloadEvent()
    fireWindow(page.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 1, "background domain's live envelope bytes are checked before leaving")
    backing.set(`kgm.p2a.recovery.v1.${RKEY}`, rawA)
    ev = beforeUnloadEvent()
    fireWindow(page.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 0)
  }
  {
    const backing = new Map()
    const locks = fakeWebLocks()
    const page = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => page.state.webState.value === 'ready', 'ready')
    typeDraft(page.state, 'PA-op-guard')
    await page.state.webFlushSeal()
    const raw0 = storageRaw(backing)
    let ev = beforeUnloadEvent()
    fireWindow(page.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 0, 'sealed draft with matching number/baseline does not block')
    // a number-only edit that has NOT landed yet must block leaving
    page.state.updateWebOpNo({ target: { value: 'O9' } })
    ev = beforeUnloadEvent()
    fireWindow(page.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 1, 'an unlanded number-only edit blocks leaving')
    await page.state.webFlushSeal()
    assert.equal(page.state.webSealState.value, 'sealed')
    assert.notEqual(storageRaw(backing), raw0)
    ev = beforeUnloadEvent()
    fireWindow(page.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 0, 'after the number edit lands the page may leave')
    // a baseline-only edit that has NOT landed yet must block leaving
    page.state.updateWebBaseline({ target: { value: '7' } })
    ev = beforeUnloadEvent()
    fireWindow(page.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 1, 'an unlanded baseline-only edit blocks leaving')
    await page.state.webFlushSeal()
    ev = beforeUnloadEvent()
    fireWindow(page.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 0)
    // active domain live check without events
    const rawOk = storageRaw(backing)
    backing.set(`kgm.p2a.recovery.v1.${RKEY}`, rawOk + 'x')
    ev = beforeUnloadEvent()
    fireWindow(page.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 1, 'active domain live envelope bytes are checked before leaving')
    backing.set(`kgm.p2a.recovery.v1.${RKEY}`, rawOk)
    ev = beforeUnloadEvent()
    fireWindow(page.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 0)
  }

  // (k) same draft TEXT but another op number/baseline in the slot is NOT
  // claimed by text after a re-verify: conflict, never an overwrite.
  {
    const backing = new Map()
    const locks = fakeWebLocks()
    const A = await mountRecovery({ script: [sessionRecovery(), sessionRecovery()], backing, locks })
    await waitUntil(() => A.state.webState.value === 'ready', 'A ready')
    typeDraft(A.state, 'same-text')
    await A.state.webFlushSeal() // A's own record: op '' / baseline 1
    const rawA = storageRaw(backing)
    const B = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => B.state.webDraft.value === 'same-text' && B.state.webSealState.value === 'sealed', 'B restored')
    B.state.updateWebOpNo({ target: { value: 'O2' } })
    B.state.updateWebBaseline({ target: { value: '5' } })
    await B.state.webFlushSeal()
    const rawB = storageRaw(backing)
    assert.notEqual(rawB, rawA)
    assert.equal(B.state.webSealState.value, 'sealed')
    await A.state.recheckWebSession() // script #2: same identity again
    await waitUntil(() => A.state.webDraft.value === 'same-text', 'A keeps its draft')
    await new Promise((r) => setTimeout(r, 350))
    assert.equal(storageRaw(backing), rawB, 'same text with another number is never overwritten by a text claim')
    assert.equal(A.state.webSealState.value, 'conflict', 'same text + different op field => conflict, not a text claim')
    assert.equal(A.state.webDraft.value, 'same-text')
    assert.equal(A.state.webOpNoInput.value, '', "A does not display the other page's number")
    assert.equal(A.state.webBaselineInput.value, 1)
    let ev = beforeUnloadEvent()
    fireWindow(A.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 1, 'A draft guarded')
    await A.state.sealWebDraftNow()
    assert.equal(storageRaw(backing), rawB, 'no later seal attempt overwrites the other page either')
    const cold = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => cold.state.webChooserDrafts.value.length === 2, 'same-text drafts are TWO separate records')
    const entries = cold.state.webChooserDrafts.value
    assert.deepEqual(Array.from(entries, (d) => d.draft), ['same-text', 'same-text'])
    const bEntry = entries.find((d) => d.opNo === 'O2')
    assert.ok(bEntry, "B's op number preserved in its own record")
    assert.equal(bEntry.baseline, 5, "B's baseline preserved")
    const aEntry = entries.find((d) => d.opNo === '')
    assert.ok(aEntry, "A's record keeps its own empty number")
    assert.equal(aEntry.baseline, 1)
    // explicit teacher choice: keep B's record (nothing silently adopted before)
    assert.equal(cold.state.webDraft.value, '')
    cold.state.adoptWebChooserDraft(bEntry)
    assert.equal(cold.state.webDraft.value, 'same-text')
    assert.equal(cold.state.webOpNoInput.value, 'O2', "B's op number preserved")
    assert.equal(cold.state.webBaselineInput.value, 5, "B's baseline preserved")
    assert.equal(cold.state.webSealState.value, 'sealed')
    assert.equal(recordKeys(backing).length, 2, 'adopting one record never deletes the other')
  }

  // (l1) another tab can NOT write over an unresolved submission: its stale
  // compare fails, the submitted record stays in the slot, both inputs kept.
  {
    const backing = new Map()
    const locks = fakeWebLocks()
    const A = await mountRecovery({ script: [sessionRecovery(), 'network-error'], backing, locks })
    await waitUntil(() => A.state.webState.value === 'ready', 'A ready')
    typeDraft(A.state, 'PA-pending-draft')
    A.state.webOpNoInput.value = 'O1'
    A.state.webBaselineInput.value = 1
    await A.state.webFlushSeal()
    const B = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => B.state.webDraft.value === 'PA-pending-draft' && B.state.webSealState.value === 'sealed', 'B restored base')
    await A.state.submitWebPending() // POST lost => pending unknown
    assert.equal(A.state.webSubmittedOp.value.op_no, 'O1')
    const rawSub = storageRaw(backing)
    typeDraft(B.state, 'B-edit')
    await B.state.webFlushSeal()
    assert.equal(B.state.webSealState.value, 'sealed', 'B lands as its own independent record')
    assert.equal(storageRaw(backing), rawSub, 'the unresolved submitted record is never replaced')
    assert.equal(recordKeys(backing).length, 2, 'the pending record and B edit are separate records')
    assert.equal(B.state.webDraft.value, 'B-edit')
    let ev = beforeUnloadEvent()
    fireWindow(B.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 0, 'B edit is covered by its own record')
    assert.equal(A.state.webSubmittedOp.value.op_no, 'O1')
  }

  // (l2) the pending original number survives a peer replace AND a re-verify:
  // it stays visible, is queried GET-only (once, by the original number), is
  // never re-sent, and the peer record is never claimed or touched.
  {
    const backing = new Map()
    const locks = fakeWebLocks()
    // build a valid peer envelope (same draft text, op O2 / baseline 5)
    const peerBacking = new Map()
    const peer = await mountRecovery({ script: [sessionRecovery()], backing: peerBacking })
    await waitUntil(() => peer.state.webState.value === 'ready', 'peer ready')
    typeDraft(peer.state, 'PA-pending-draft')
    peer.state.updateWebOpNo({ target: { value: 'O2' } })
    peer.state.updateWebBaseline({ target: { value: '5' } })
    await peer.state.webFlushSeal()
    const rawPeer = storageRaw(peerBacking)
    assert.ok(rawPeer)
    const script = [sessionRecovery(), 'network-error', sessionRecovery(), 'network-error']
    const A = await mountRecovery({ script, backing, locks })
    await waitUntil(() => A.state.webState.value === 'ready', 'A ready')
    typeDraft(A.state, 'PA-pending-draft')
    A.state.webOpNoInput.value = 'O1'
    A.state.webBaselineInput.value = 1
    await A.state.webFlushSeal()
    await A.state.submitWebPending() // POST rejected => pending unknown
    assert.equal(A.state.webSubmittedOp.value.op_no, 'O1')
    backing.set(slotKey, rawPeer)
    fireWindow(A.harness, 'storage', { key: slotKey, newValue: rawPeer })
    assert.equal(A.state.webSealState.value, 'conflict')
    assert.equal(A.state.webSubmittedOp.value.op_no, 'O1', 'pending original number survives the peer replace')
    await A.state.recheckWebSession() // session #3: same identity again
    await waitUntil(() => A.state.webIdentity.value?.profile_id === 'PA', 're-verified')
    await waitUntil(() => A.state.webReceipt.value?.status === 'unknown', 'auto lookup by the pending original number')
    assert.equal(A.state.webSubmittedOp.value?.op_no, 'O1', 'pending original number survives re-verification')
    assert.equal(A.state.webOpNoInput.value, 'O1', 'the displayed number is our pending original one')
    assert.equal(A.state.webBaselineInput.value, 1)
    assert.equal(A.state.webSealState.value, 'conflict', "the peer's same-text record is never claimed")
    assert.equal(A.state.webPendingLost.value, 1)
    assert.equal(A.log.log.filter((e) => e.method === 'POST').length, 1, 'never re-sent')
    assert.equal(A.log.log.filter((e) => e.method === 'GET' && e.url === '/api/web/pending-operations/O1').length, 1, 'one GET lookup by the original number')
    assert.equal(A.log.log.filter((e) => e.method === 'GET' && e.url === '/api/web/session').length, 2)
    assert.equal(A.log.log.length, 4, 'exactly session + POST + session + one lookup GET')
    assert.equal(storageRaw(backing), rawPeer, 'the peer record is untouched')
    let ev = beforeUnloadEvent()
    fireWindow(A.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 1)
  }

  // (m) storage unavailable (writes throw / quota): fail closed — nothing is
  // written, the input stays guarded and submit never POSTs.
  {
    const page = await mountWeb({
      script: [sessionRecovery()],
      localStorageMock: {
        getItem() { return null },
        setItem() { throw new Error('quota') },
        removeItem() { throw new Error('quota') },
      },
      location: { origin: ORIGIN, protocol: 'http:', hostname: '127.0.0.1' },
    })
    await waitUntil(() => page.state.webState.value === 'ready', 'ready')
    typeDraft(page.state, 'PA-quota')
    await page.state.webFlushSeal()
    assert.equal(page.state.webSealState.value, 'failed')
    let ev = beforeUnloadEvent()
    fireWindow(page.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 1)
    page.state.webOpNoInput.value = 'O1'
    page.state.webBaselineInput.value = 1
    await page.state.submitWebPending()
    assert.equal(page.log.log.filter((e) => e.method === 'POST').length, 0, 'no POST without a landed seal')
  }

  ok('recovery: Web Locks exclusive compare-set/remove (fail closed, stale in-lock abort); storage events protect old input; conflicts land as independent records; pending original number kept across peer/switch/reverify; live pre-leave record check; text never claimed by text alone; late matched never misclaims protection; identity-return keeps unsealed draft+op; multi-draft chooser keeps both')
}

async function testWebRecoveryPlanBRound5() {
  const draft = 'PA-submit-marker'
  const fp = await sha256Of(draft)
  const sub = { op_no: 'O1', baseline: 1, content_fp: fp }
  const slotKey = `kgm.p2a.recovery.v1.${RKEY}`
  const lockName = `kgm.p2a.recovery.lock.v1.${RKEY}`
  const tempLocation = { origin: ORIGIN, protocol: 'http:', hostname: '127.0.0.1', search: '?temporary=1' }

  // (1) absolute expires_at (epoch ms): explicitly expired or invalid at load
  // LOCKS (fail closed), never shows the stored record nor an in-memory old
  // draft; the same person re-verifying recovers.
  {
    const backing = new Map()
    const seed = await mountRecovery({ script: [sessionRecovery()], backing })
    await waitUntil(() => seed.state.webState.value === 'ready', 'seed ready')
    typeDraft(seed.state, 'PA-locked-draft')
    await seed.state.webFlushSeal()
    const raw = storageRaw(backing)
    assert.ok(raw)
    const expired = sessionRecovery(IDENTITY_A, recoveryGrant(RKEY, KEY_B64, { expires_at: Date.now() - 1000 }))
    const cold = await mountRecovery({ script: [expired, sessionRecovery()], backing })
    await waitUntil(() => cold.state.webState.value === 'expired', 'explicit expired grant locks')
    assert.equal(cold.state.webErrorCode.value, 'WEB_RECOVERY_EXPIRED')
    assert.equal(cold.state.webDraft.value, '', 'expired grant never displays the stored draft')
    assert.equal(cold.state.webRecovery.value, null)
    assert.equal(storageRaw(backing), raw, 'records are kept untouched while locked')
    const html = await renderAppWithState(cold.state)
    assert.match(html, /data-web-error="expired"/)
    assert.doesNotMatch(html, new RegExp('PA-locked-draft'))
    await cold.state.recheckWebSession()
    await waitUntil(() => cold.state.webState.value === 'ready', 're-verified')
    await waitUntil(() => cold.state.webDraft.value === 'PA-locked-draft', 'same-person re-verify recovers')
    assert.equal(cold.state.webSealState.value, 'sealed')
  }
  // (2) an in-memory old draft is NOT shown while expired/invalid, and returns
  // only after a valid re-verification.
  {
    const backing = new Map()
    const expired = sessionRecovery(IDENTITY_A, recoveryGrant(RKEY, KEY_B64, { expires_at: Date.now() - 500 }))
    const page = await mountRecovery({ script: [sessionRecovery(), expired, sessionRecovery()], backing })
    await waitUntil(() => page.state.webState.value === 'ready', 'ready')
    typeDraft(page.state, 'mem-old')
    await page.state.recheckWebSession() // -> expired grant
    await waitUntil(() => page.state.webState.value === 'expired', 'expired hides memory draft')
    assert.equal(page.state.webDraft.value, '', 'in-memory old draft is not displayed while locked')
    await page.state.recheckWebSession() // -> valid again
    await waitUntil(() => page.state.webState.value === 'ready', 'ready again')
    await waitUntil(() => page.state.webDraft.value === 'mem-old', 'memory draft returns after valid re-verify')
  }
  // (3) explicitly invalid expires_at values lock with the fixed invalid code
  for (const bad of ['2030-01-01T00:00:00Z', 0, -1, 1.5]) {
    const grant = sessionRecovery(IDENTITY_A, recoveryGrant(RKEY, KEY_B64, { expires_at: bad }))
    const page = await mountRecovery({ script: [grant], backing: new Map() })
    await waitUntil(() => page.state.webState.value === 'expired', `invalid expires_at ${String(bad)} locks`)
    assert.equal(page.state.webErrorCode.value, 'WEB_RECOVERY_INVALID')
    assert.equal(page.state.webDraft.value, '')
  }
  // (4) legacy synthetic boundary without expires_at: bounded by a FINITE
  // local default for this page session only (never a real authorization)
  {
    const page = await mountRecovery({ script: [sessionRecovery()], backing: new Map() })
    await waitUntil(() => page.state.webState.value === 'ready', 'ready')
    const g = page.state.webRecovery.value
    assert.ok(g)
    assert.equal(g.defaultBound, true)
    assert.ok(Number.isFinite(g.expiresAt))
    assert.ok(g.expiresAt > Date.now())
    assert.ok(g.expiresAt <= Date.now() + 30 * 60 * 1000 + 2000, 'finite default upper bound')
  }
  // (5) in-session expiry timer locks (hides draft, keeps ciphertext) and a
  // later valid re-verify restores it.
  {
    const backing = new Map()
    // Start the 900 ms grant when the mock answers, after SFC compilation.
    const short = () => jsonResponse(sessionRecovery(
      IDENTITY_A, recoveryGrant(RKEY, KEY_B64, { expires_at: Date.now() + 900 }),
    ))
    const page = await mountRecovery({ script: [short, sessionRecovery()], backing })
    await waitUntil(() => page.state.webState.value === 'ready', 'ready')
    typeDraft(page.state, 'PA-exp-editor')
    await page.state.webFlushSeal()
    assert.equal(page.state.webSealState.value, 'sealed')
    await waitUntil(() => page.state.webState.value === 'expired', 'expiry timer locks the page', 900)
    assert.equal(page.state.webErrorCode.value, 'WEB_RECOVERY_EXPIRED')
    assert.equal(page.state.webDraft.value, '', 'expired: draft view cleared')
    assert.ok(storageRaw(backing), 'ciphertext kept after expiry')
    // the sealed draft was covered before expiry: nothing is silently lost
    let ev = beforeUnloadEvent()
    fireWindow(page.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 0, 'covered record does not block leave after expiry')
    await page.state.recheckWebSession()
    await waitUntil(() => page.state.webState.value === 'ready', 're-verified after expiry')
    await waitUntil(() => page.state.webDraft.value === 'PA-exp-editor', 'draft recovered after re-verify')
    assert.equal(page.state.webSealState.value, 'sealed')
  }
  // (6) 401 and 403 (including device revoked) hide immediately and keep the
  // record; the explicit page-lock button locks WITHOUT any server request.
  {
    const backing = new Map()
    const script = [
      sessionRecovery(),
      sessionError(401, 'WEB_SESSION_REQUIRED'),
      sessionRecovery(),
      sessionError(403, 'WEB_DEVICE_REVOKED'),
      sessionRecovery(),
    ]
    const page = await mountRecovery({ script, backing })
    await waitUntil(() => page.state.webState.value === 'ready', 'ready')
    typeDraft(page.state, 'PA-revoked-keep')
    await page.state.webFlushSeal()
    const raw = storageRaw(backing)
    await page.state.recheckWebSession() // -> 401
    await waitUntil(() => page.state.webState.value === 'unauthenticated', '401 hides')
    assert.equal(page.state.webDraft.value, '')
    assert.equal(storageRaw(backing), raw, '401 keeps the record')
    await page.state.recheckWebSession() // -> ready
    await waitUntil(() => page.state.webDraft.value === 'PA-revoked-keep', 'same identity re-verify after 401')
    await page.state.recheckWebSession() // -> 403 WEB_DEVICE_REVOKED
    await waitUntil(() => page.state.webState.value === 'revoked', 'device revoked hides')
    assert.equal(page.state.webDraft.value, '')
    assert.equal(storageRaw(backing), raw, 'device revoked keeps the record')
    await page.state.recheckWebSession() // -> ready again
    await waitUntil(() => page.state.webDraft.value === 'PA-revoked-keep', 'same identity re-verify after revoke')
    // explicit local page lock: zero network requests, hides at once, keeps record
    const logBefore = page.log.log.length
    page.state.lockWebPage()
    assert.equal(page.state.webState.value, 'locked')
    assert.equal(page.state.webErrorCode.value, 'WEB_PAGE_LOCKED')
    assert.equal(page.state.webDraft.value, '')
    assert.equal(page.log.log.length, logBefore, 'page lock issues no server request')
    assert.equal(storageRaw(backing), raw)
    const html = await renderAppWithState(page.state)
    assert.match(html, /data-web-error="locked"/)
    assert.match(html, /本页已锁定/)
    await page.state.recheckWebSession() // -> ready (script #5)
    await waitUntil(() => page.state.webDraft.value === 'PA-revoked-keep', 're-verify after page lock recovers')
  }
  // (7) normal key rotation (old_key_b64): old records stay readable, are
  // re-encrypted to the CURRENT key inside the lock AFTER the new ciphertext
  // is verified; a failed rotation keeps the original untouched; with the old
  // key retired the old record is kept, hidden, never overwritten.
  {
    const backing = new Map()
    const seed = await mountRecovery({ script: [sessionRecovery()], backing })
    await waitUntil(() => seed.state.webState.value === 'ready', 'seed ready')
    typeDraft(seed.state, 'PA-rot-draft')
    await seed.state.webFlushSeal()
    const rawOld = storageRaw(backing)
    assert.ok(rawOld)
    // rotation grace: current key K2, old key K1 read-only
    const rotGrant = sessionRecovery(IDENTITY_A, recoveryGrant(RKEY, KEY2_B64, { old_key_b64: KEY_B64 }))
    const cold = await mountRecovery({ script: [rotGrant], backing })
    await waitUntil(() => cold.state.webDraft.value === 'PA-rot-draft', 'old-key record readable and rotated')
    assert.equal(cold.state.webSealState.value, 'sealed')
    const rawNew = storageRaw(backing)
    assert.notEqual(rawNew, rawOld, 'record re-encrypted to the current key')
    assert.equal(recordKeys(backing).length, 1, 'rotation replaces in place (no extra record)')
    assert.equal(cold.state.webRotationNote.value, false)
    let ev = beforeUnloadEvent()
    fireWindow(cold.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 0, 'rotated record covers the draft')
    // old key retired: the new key alone opens the rotated record
    const after = await mountRecovery({ script: [sessionRecovery(IDENTITY_A, recoveryGrant(RKEY, KEY2_B64))], backing })
    await waitUntil(() => after.state.webDraft.value === 'PA-rot-draft', 'rotated record opens with the new key alone')
    assert.equal(after.state.webSealState.value, 'sealed')
  }
  {
    // rotation failure (locks unavailable): the ORIGINAL record is untouched
    // and still readable with old_key_b64; a later old-key-less mount cannot
    // open it, keeps it, shows nothing and never overwrites.
    const backing = new Map()
    const seed = await mountRecovery({ script: [sessionRecovery()], backing })
    await waitUntil(() => seed.state.webState.value === 'ready', 'seed ready')
    typeDraft(seed.state, 'PA-rot-fail')
    await seed.state.webFlushSeal()
    const rawOld = storageRaw(backing)
    const rotGrant = sessionRecovery(IDENTITY_A, recoveryGrant(RKEY, KEY2_B64, { old_key_b64: KEY_B64 }))
    const page = await mountRecovery({ script: [rotGrant], backing, locks: null })
    await waitUntil(() => page.state.webDraft.value === 'PA-rot-fail', 'old record still readable when rotation fails')
    assert.equal(page.state.webRotationNote.value, true)
    assert.equal(storageRaw(backing), rawOld, 'failed rotation never overwrites the original')
    const html = await renderAppWithState(page.state)
    assert.match(html, /data-d1="web-rotation-note"/)
    let ev = beforeUnloadEvent()
    fireWindow(page.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 0)
    // old key retired after the failed rotation: undecryptable record KEPT
    const retired = await mountRecovery({ script: [sessionRecovery(IDENTITY_A, recoveryGrant(RKEY, KEY2_B64))], backing })
    await waitUntil(() => retired.state.webRecoveryError.value === true, 'old-key-only record is rejected after retirement')
    assert.equal(retired.state.webDraft.value, '')
    assert.equal(retired.state.webSealState.value, 'failed')
    assert.equal(storageRaw(backing), rawOld, 'unreadable record kept untouched')
  }
  // (8) temporary (public computer) mode from the very first load
  // (?temporary=1): zero storage reads/writes, zero locks, no retained draft.
  {
    const backing = new Map()
    const locks = fakeWebLocks()
    const page = await mountWeb({
      script: [sessionRecovery()],
      localStorageMock: functionalStorage(backing),
      location: tempLocation,
      locks,
    })
    await waitUntil(() => page.state.webState.value === 'ready', 'temp ready')
    assert.equal(page.state.webTemporaryMode.value, true)
    assert.equal(page.state.webRecovery.value, null, 'temporary mode never keeps a grant')
    assert.equal(page.state.webSealState.value, 'off')
    assert.equal(page.storage.get, 0, 'temporary mode: zero storage reads')
    typeDraft(page.state, 'TMP-draft')
    await new Promise((r) => setTimeout(r, 320))
    assert.equal(page.state.webDraft.value, 'TMP-draft')
    assert.equal(page.storage.get, 0, 'temporary mode: zero storage reads while typing')
    assert.equal(page.storage.set, 0, 'temporary mode: zero storage writes')
    assert.equal(locks.calls, 0, 'temporary mode: zero lock requests')
    assert.equal(backing.size, 0)
    let ev = beforeUnloadEvent()
    fireWindow(page.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 1, 'temporary draft still blocks silent leave')
    assert.equal(page.storage.get, 0, 'temporary leave guard never reads storage')
    const html = await renderAppWithState(page.state)
    assert.match(html, /data-d1="web-temporary-toggle"/)
    assert.match(html, /data-d1="web-temporary-note"/)
    assert.match(html, /临时使用/)
    assert.match(html, /data-save="unsaved"/)
    assert.match(html, /尚未保存/)
    assert.doesNotMatch(html, /data-d1="web-recovery"/)
    assert.doesNotMatch(html, /已保存到园所服务器/)
    // programmatic submit is refused in temporary mode (never sends without a
    // local landed record)
    await page.state.submitWebPending()
    assert.equal(page.log.log.length, 1, 'temporary mode issues no POST')
    // reload in the same profile: nothing was retained
    page.harness.unmount()
    const again = await mountWeb({
      script: [sessionRecovery()],
      localStorageMock: functionalStorage(backing),
      location: tempLocation,
      locks,
    })
    await waitUntil(() => again.state.webState.value === 'ready', 'temp reload ready')
    assert.equal(again.state.webDraft.value, '')
    assert.equal(again.storage.set, 0)
  }
  // (9) in-page toggle: refuses while a restored draft exists (never carries a
  // restored draft); switching to temporary keeps every staged record and is
  // zero storage/locks; switching back re-verifies; the stored record remains
  // recoverable.
  {
    const backing = new Map()
    const locks = fakeWebLocks()
    const P = await mountRecovery({ script: [sessionRecovery(), sessionRecovery()], backing, locks })
    await waitUntil(() => P.state.webState.value === 'ready', 'P ready')
    const Q = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => Q.state.webState.value === 'ready', 'Q ready')
    typeDraft(Q.state, 'other-draft')
    await Q.state.webFlushSeal()
    const rawQ = storageRaw(backing)
    assert.ok(rawQ)
    await P.state.recheckWebSession() // session #2: cold single -> restored
    await waitUntil(() => P.state.webDraft.value === 'other-draft', 'P restored the staged draft')
    P.state.updateWebTemporary({ target: { checked: true } })
    assert.equal(P.state.webTemporaryMode.value, false, 'cannot switch to temporary with a restored draft in the editor')
    assert.match(P.state.webTemporaryNotice.value, /无法切换临时使用/)
    assert.ok(P.state.webTemporaryNotice.value.includes('/web.html?temporary=1'), 'refusal points to the new-page temporary entry')
    assert.ok(P.state.webTemporaryNotice.value.includes('清空编辑区会删除'), 'refusal warns that clearing would delete the sealed ciphertext')
    assert.ok(!P.state.webTemporaryNotice.value.includes('请先清空'), 'refusal must not guide clearing')
    assert.equal(P.state.webDraft.value, 'other-draft', 'draft preserved')
    assert.equal(storageRaw(backing), rawQ, 'record preserved')
  }
  {
    const backing = new Map()
    const locks = fakeWebLocks()
    const PB = { ...IDENTITY_A, profile_id: 'PB' }
    const R = await mountRecovery({
      script: [sessionRecovery(), sessionRecovery(), sessionOk(PB), sessionRecovery(), sessionRecovery()],
      backing,
      locks,
    })
    await waitUntil(() => R.state.webState.value === 'ready', 'R ready')
    const S = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => S.state.webState.value === 'ready', 'S ready')
    typeDraft(S.state, 'other-draft')
    await S.state.webFlushSeal()
    const rawQ = storageRaw(backing)
    assert.ok(rawQ)
    const snapGet = R.storage.get
    const snapSet = R.storage.set
    const snapLocks = locks.calls
    R.state.updateWebTemporary({ target: { checked: true } })
    await waitUntil(() => R.state.webState.value === 'ready' && R.state.webTemporaryMode.value === true && R.state.webRecovery.value === null, 'R temp ready')
    assert.equal(R.state.webTemporaryNotice.value, '')
    assert.equal(R.storage.get, snapGet, 'switch to temporary: zero storage reads')
    assert.equal(R.storage.set, snapSet, 'switch to temporary: zero storage writes')
    assert.equal(locks.calls, snapLocks, 'switch to temporary: zero lock requests')
    assert.equal(storageRaw(backing), rawQ, 'switch to temporary keeps existing staged records')
    assert.equal(R.state.webDraft.value, '', 'normal unsubmitted input is not carried into temporary mode')
    typeDraft(R.state, 'TMP-in-page')
    await new Promise((r) => setTimeout(r, 300))
    assert.equal(R.storage.set, snapSet, 'temporary typing writes nothing')
    assert.equal(locks.calls, snapLocks, 'temporary typing requests no lock')
    assert.equal(R.state.webDraft.value, 'TMP-in-page')
    // switching to ANOTHER identity inside temporary mode: PB never sees A's
    // temporary draft; coming back A still has its in-page temporary draft
    await R.state.recheckWebSession() // #3 -> PB (sessionOk)
    await waitUntil(() => R.state.webIdentity.value?.profile_id === 'PB', 'PB ready in temporary mode')
    assert.equal(R.state.webDraft.value, '', 'PB never sees the temporary draft')
    assert.equal(R.state.webTemporaryMode.value, true)
    assert.equal(R.storage.get, snapGet, 'temporary identity switch: zero storage reads')
    assert.equal(R.storage.set, snapSet, 'temporary identity switch: zero storage writes')
    assert.equal(locks.calls, snapLocks, 'temporary identity switch: zero lock requests')
    // leaving from PB (own editor empty) still sees A's unsaved temporary
    // input: cancel first and keep mode + every input; prompt never reveals
    // draft content.
    let confirmMsg = ''
    R.harness.window.confirm = (message) => { confirmMsg = String(message); return false }
    const cancelTarget = { checked: false }
    R.state.updateWebTemporary({ target: cancelTarget })
    assert.equal(R.state.webTemporaryMode.value, true, 'cancelled exit keeps temporary mode')
    assert.equal(cancelTarget.checked, true, 'cancelled checkbox stays checked')
    assert.equal(R.state.webDraft.value, '', 'cancelled exit keeps the current identity editor unchanged')
    assert.ok(confirmMsg.includes('放弃'), 'confirmation explicitly asks to discard')
    assert.ok(confirmMsg.includes('切换身份'), 'confirmation covers other identities temporary input')
    assert.ok(!confirmMsg.includes('TMP-in-page'), 'confirmation never reveals draft content')
    assert.match(R.state.webTemporaryNotice.value, /已取消退出临时使用/)
    assert.equal(R.storage.set, snapSet, 'cancelled exit writes nothing')
    assert.equal(R.storage.get, snapGet, 'cancelled exit reads no storage')
    // no confirmation capability at all: mode and input are kept as well
    R.harness.window.confirm = undefined
    const noConfirmTarget = { checked: false }
    R.state.updateWebTemporary({ target: noConfirmTarget })
    assert.equal(R.state.webTemporaryMode.value, true, 'missing confirm keeps temporary mode')
    assert.equal(noConfirmTarget.checked, true, 'missing confirm keeps the checkbox checked')
    assert.match(R.state.webTemporaryNotice.value, /无法确认/)
    assert.equal(R.storage.set, snapSet, 'missing confirm writes nothing')
    await R.state.recheckWebSession() // #4 -> back to A (still temporary)
    await waitUntil(() => R.state.webIdentity.value?.profile_id === 'PA', 'A back in temporary mode')
    await waitUntil(() => R.state.webDraft.value === 'TMP-in-page', 'A keeps its in-page temporary draft after cancel/no-confirm')
    // explicit up-front confirmation: the temporary text is NOT carried into
    // normal mode and NOT auto-persisted; fixed notice shown; normal record stays
    confirmMsg = ''
    R.harness.window.confirm = (message) => { confirmMsg = String(message); return true }
    R.state.updateWebTemporary({ target: { checked: false } })
    assert.ok(confirmMsg.includes('放弃'), 'exit asks for explicit confirmation before clearing')
    assert.ok(!confirmMsg.includes('TMP-in-page'), 'confirm prompt never reveals draft content')
    await waitUntil(() => R.state.webState.value === 'ready' && R.state.webTemporaryMode.value === false, 'R normal again')
    await waitUntil(() => R.state.webDraft.value === 'other-draft', 'stored record recovered after leaving temporary')
    assert.equal(R.state.webSealState.value, 'sealed')
    assert.ok(R.state.webTemporaryNotice.value.includes('不会带入常用模式'), 'fixed notice: temporary text is not carried into normal mode')
    assert.equal(R.storage.set, snapSet, 'leaving temporary never auto-persists the temporary draft')
    assert.equal(recordKeys(backing).length, 1, 'only the pre-existing staged record exists')
    assert.equal(storageRaw(backing), rawQ, 'pre-existing staged record untouched')
  }
  // (10) pending never switches to temporary (no lost pending number)
  {
    const backing = new Map()
    const locks = fakeWebLocks()
    const page = await mountRecovery({ script: [sessionRecovery(), 'network-error'], backing, locks })
    await waitUntil(() => page.state.webState.value === 'ready', 'ready')
    typeDraft(page.state, draft)
    page.state.webOpNoInput.value = 'O1'
    page.state.webBaselineInput.value = 1
    await page.state.webFlushSeal()
    await page.state.submitWebPending()
    assert.equal(page.state.webSubmittedOp.value.op_no, 'O1')
    page.state.updateWebTemporary({ target: { checked: true } })
    assert.equal(page.state.webTemporaryMode.value, false, 'cannot switch to temporary while pending')
    assert.match(page.state.webTemporaryNotice.value, /无法切换临时使用/)
    assert.equal(page.state.webSubmittedOp.value.op_no, 'O1')
  }
  // (11) two independent stored drafts: cold open never adopts silently; the
  // teacher keeps one (adopt) or saves a copy as its OWN new record; nothing
  // is overwritten or deleted; pending records can NOT be saved-as.
  {
    const backing = new Map()
    const locks = fakeWebLocks()
    const A = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    const B = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => A.state.webState.value === 'ready' && B.state.webState.value === 'ready', 'both ready')
    typeDraft(A.state, 'draft-A')
    A.state.webOpNoInput.value = 'O1'
    A.state.webBaselineInput.value = 1
    await A.state.webFlushSeal()
    typeDraft(B.state, 'draft-B')
    B.state.webOpNoInput.value = 'O2'
    B.state.webBaselineInput.value = 1
    await B.state.webFlushSeal()
    assert.equal(recordKeys(backing).length, 2, 'two drafts land as two independent records')
    const rawBase = storageRaw(backing)
    const rawBRecord = recordKeys(backing).map((k) => backing.get(k)).find((v) => v !== rawBase)
    assert.ok(rawBRecord)
    let ev = beforeUnloadEvent()
    fireWindow(A.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 0)
    ev = beforeUnloadEvent()
    fireWindow(B.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 0)
    const C = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => C.state.webChooserDrafts.value.length === 2, 'chooser lists both drafts')
    assert.equal(C.state.webDraft.value, '', 'no draft silently adopted on cold open')
    let html = await renderAppWithState(C.state)
    assert.match(html, /data-d1="web-chooser"/)
    assert.match(html, /data-d1="web-chooser-adopt"/)
    assert.match(html, /data-d1="web-chooser-saveas"/)
    const entries = C.state.webChooserDrafts.value
    const entryA = entries.find((d) => d.opNo === 'O1')
    const entryB = entries.find((d) => d.opNo === 'O2')
    assert.equal(entryA.draft, 'draft-A')
    assert.equal(entryB.draft, 'draft-B')
    // keep A: loaded into the editor; B's record is untouched
    C.state.adoptWebChooserDraft(entryA)
    assert.equal(C.state.webDraft.value, 'draft-A')
    assert.equal(C.state.webOpNoInput.value, 'O1')
    assert.equal(C.state.webSealState.value, 'sealed')
    assert.equal(C.state.webChooserDrafts.value.length, 0)
    assert.equal(recordKeys(backing).length, 2)
    assert.equal(storageRaw(backing), rawBase)
    ev = beforeUnloadEvent()
    fireWindow(C.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 0, 'adopted record covers the draft')
    // second cold open: save-as a COPY of B as its own new record
    const D = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => D.state.webChooserDrafts.value.length === 2, 'D chooser')
    const dEntryB = D.state.webChooserDrafts.value.find((d) => d.opNo === 'O2')
    await D.state.saveAsWebChooserDraft(dEntryB)
    assert.equal(recordKeys(backing).length, 3, 'save-as creates a new independent record')
    assert.equal(storageRaw(backing), rawBase, 'source records are not overwritten')
    assert.ok(D.state.webSaveAsNotice.value.includes('已另存为独立草稿'))
    html = await renderAppWithState(D.state)
    assert.match(html, /data-d1="web-saveas-notice"/)
    const E = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => E.state.webChooserDrafts.value.length === 3, 'the saved copy is itself recoverable')
  }
  {
    // pending (submitted) record inside a two-draft chooser: save-as refused,
    // adopting it restores the PENDING original number (GET-only, no re-send)
    const backing = new Map()
    const locks = fakeWebLocks()
    const A = await mountRecovery({ script: [sessionRecovery(), 'network-error'], backing, locks })
    const B = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => A.state.webState.value === 'ready' && B.state.webState.value === 'ready', 'both ready')
    typeDraft(A.state, 'P-draft')
    A.state.webOpNoInput.value = 'O1'
    A.state.webBaselineInput.value = 1
    await A.state.webFlushSeal()
    await A.state.submitWebPending() // POST lost => pending unknown on the base record
    assert.equal(A.state.webSubmittedOp.value.op_no, 'O1')
    const rawSub = storageRaw(backing)
    typeDraft(B.state, 'B-unsent') // B has no own record: base taken → fresh record
    await B.state.webFlushSeal()
    assert.equal(recordKeys(backing).length, 2)
    assert.equal(storageRaw(backing), rawSub, 'pending record untouched')
    const F = await mountRecovery({ script: [sessionRecovery(), 'network-error'], backing, locks })
    await waitUntil(() => F.state.webChooserDrafts.value.length === 2, 'F chooser')
    const subEntry = F.state.webChooserDrafts.value.find((d) => d.submitted)
    const plainEntry = F.state.webChooserDrafts.value.find((d) => !d.submitted)
    assert.ok(subEntry)
    assert.equal(subEntry.draft, 'P-draft')
    assert.equal(subEntry.opNo, 'O1')
    assert.equal(plainEntry.draft, 'B-unsent')
    await F.state.saveAsWebChooserDraft(subEntry)
    assert.equal(recordKeys(backing).length, 2, 'pending draft cannot be saved-as')
    F.state.adoptWebChooserDraft(subEntry)
    assert.equal(F.state.webDraft.value, 'P-draft')
    assert.equal(F.state.webSubmittedOp.value.op_no, 'O1')
    assert.equal(F.state.webBaselineInput.value, 1)
    assert.equal(F.state.webPendingLost.value, 1)
    assert.equal(F.state.webPendingUnsent.value, 0)
    await waitUntil(() => F.log.log.filter((e) => e.method === 'GET' && e.url === '/api/web/pending-operations/O1').length === 1, 'adopted pending looked up by original number')
    assert.equal(F.log.log.filter((e) => e.method === 'POST').length, 0)
    await F.state.submitWebPending()
    assert.equal(F.log.log.filter((e) => e.method === 'POST').length, 0, 'adopted pending never re-sends')
    const html = await renderAppWithState(F.state)
    assert.ok(html.includes('data-d1="web-draft"') && html.includes('readonly'), 'pending draft immutable')
    assert.equal(recordKeys(backing).length, 2)
    assert.equal(storageRaw(backing), rawSub)
  }
  {
    // (12) storage event while OUR unconfirmed write waits for the lock must
    // NOT change its captured expected raw: the write compares against the old
    // bytes, conflicts, and the draft lands as a NEW independent record.
    const backing = new Map()
    const locks = fakeWebLocks()
    const seed = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => seed.state.webState.value === 'ready', 'seed ready')
    typeDraft(seed.state, 'shared')
    await seed.state.webFlushSeal()
    const raw1 = storageRaw(backing)
    seed.harness.unmount()
    const A = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    const B = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => A.state.webDraft.value === 'shared' && A.state.webSealState.value === 'sealed', 'A restored')
    await waitUntil(() => B.state.webDraft.value === 'shared' && B.state.webSealState.value === 'sealed', 'B restored')
    typeDraft(A.state, 'A-upd')
    await A.state.webFlushSeal()
    const raw2 = storageRaw(backing)
    assert.notEqual(raw2, raw1)
    const release = locks.hold(lockName)
    typeDraft(B.state, 'B-upd')
    const fb = B.state.webFlushSeal()
    await waitUntil(() => locks.queued(lockName) === 1, 'B queued before storage event')
    // the event arrives while B's write is waiting for the lock
    fireWindow(B.harness, 'storage', { key: slotKey, newValue: raw2 })
    let ev = beforeUnloadEvent()
    fireWindow(B.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 1, 'coverage lost at the event; unconfirmed edit guarded')
    release()
    await fb
    assert.equal(storageRaw(backing), raw2, "A's newer record is untouched")
    assert.equal(B.state.webSealState.value, 'sealed', 'the stale-expectation write lands as an independent record')
    assert.equal(recordKeys(backing).length, 2)
    assert.equal(B.state.webDraft.value, 'B-upd')
    ev = beforeUnloadEvent()
    fireWindow(B.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 0, 'B edit is now covered by its own record')
  }
  // (13) five save prompts: 尚未保存 / 草稿已暂存到本设备 / 正在保存 /
  // 保存结果待确认; 已保存到园所服务器 is NEVER produced from a fingerprint
  // receipt (no formal body-confirmation interface in the synthetic service).
  {
    const backing = new Map()
    const locks = fakeWebLocks()
    let resolvePost
    const gate = new Promise((r) => { resolvePost = r })
    let postSeen = false
    const fetchImpl = (url, options = {}) => {
      if (String(url) === '/api/web/session') return jsonResponse(sessionRecovery())
      postSeen = true
      return gate
    }
    const page = await mountWeb({
      fetchImpl,
      localStorageMock: functionalStorage(backing),
      location: { origin: ORIGIN, protocol: 'http:', hostname: '127.0.0.1' },
      locks,
    })
    await waitUntil(() => page.state.webState.value === 'ready', 'ready')
    let html = await renderAppWithState(page.state)
    assert.match(html, /data-d1="web-save-state"/)
    assert.match(html, /data-save="unsaved"/)
    assert.match(html, /尚未保存/)
    typeDraft(page.state, draft)
    await page.state.webFlushSeal()
    assert.equal(page.state.webSealState.value, 'sealed')
    html = await renderAppWithState(page.state)
    assert.match(html, /data-save="staged"/)
    assert.match(html, /草稿已暂存到本设备/)
    page.state.webOpNoInput.value = 'O1'
    page.state.webBaselineInput.value = 1
    const sending = page.state.submitWebPending()
    await waitUntil(() => postSeen, 'POST in flight')
    html = await renderAppWithState(page.state)
    assert.match(html, /data-save="saving"/)
    assert.match(html, /正在保存/)
    resolvePost(jsonResponse(opMatched(sub)))
    await sending
    html = await renderAppWithState(page.state)
    assert.match(html, /data-save="staged"/, 'after a fingerprint-only matched receipt the text is still only "staged locally"')
    assert.doesNotMatch(html, /已保存到园所服务器/, 'fingerprint receipt must never claim server body save')
    assert.match(html, /合成回执：v2/)
    // template binding responds to UI moves: a fresh edit is 尚未保存 again,
    // re-sealing returns to 草稿已暂存到本设备.
    typeDraft(page.state, draft + '-2')
    html = await renderAppWithState(page.state)
    assert.match(html, /data-save="unsaved"/)
    assert.match(html, /尚未保存/)
    await page.state.webFlushSeal()
    html = await renderAppWithState(page.state)
    assert.match(html, /data-save="staged"/)
    assert.match(html, /草稿已暂存到本设备/)
  }
  {
    const page = await mountRecovery({ script: [sessionRecovery(), 'network-error'], backing: new Map() })
    await waitUntil(() => page.state.webState.value === 'ready', 'ready')
    typeDraft(page.state, draft)
    page.state.webOpNoInput.value = 'O1'
    page.state.webBaselineInput.value = 1
    await page.state.webFlushSeal()
    await page.state.submitWebPending()
    const html = await renderAppWithState(page.state)
    assert.match(html, /data-save="unconfirmed"/)
    assert.match(html, /保存结果待确认/)
  }

  // (14) PROTECTED input (typed/sealed under a recovery grant) is never
  // refilled from webDrafts before the grant AND key are verified: capability
  // missing / wrong key / wrong slot / expired / invalid hide draft + op +
  // baseline (no flash), keep ciphertext and memory, and a valid grant
  // recovers everything.
  {
    const script = [
      sessionRecovery(), // #1 boot
      sessionOk(IDENTITY_A), // #2 same identity, capability absent
      sessionRecovery(IDENTITY_A, recoveryGrant(RKEY, KEY2_B64)), // #3 wrong key
      sessionRecovery(IDENTITY_A, recoveryGrant(RKEY_B)), // #4 wrong slot
      sessionRecovery(IDENTITY_A, recoveryGrant(RKEY, KEY_B64, { expires_at: Date.now() - 500 })), // #5 expired
      sessionRecovery(IDENTITY_A, recoveryGrant(RKEY, KEY_B64, { expires_at: 'bad' })), // #6 invalid
      sessionRecovery(), // #7 valid again
    ]
    const backing = new Map()
    const page = await mountRecovery({ script, backing })
    await waitUntil(() => page.state.webState.value === 'ready', 'ready')
    typeDraft(page.state, 'PA-protected')
    page.state.webOpNoInput.value = 'O1'
    page.state.webBaselineInput.value = 3
    await page.state.webFlushSeal()
    assert.equal(page.state.webSealState.value, 'sealed')
    const raw = storageRaw(backing)
    assert.ok(raw)
    const hiddenEverywhere = async (label) => {
      assert.equal(page.state.webDraft.value, '', `${label}: draft hidden`)
      assert.equal(page.state.webOpNoInput.value, '', `${label}: op number hidden`)
      assert.equal(page.state.webBaselineInput.value, 1, `${label}: baseline hidden`)
      const html = await renderAppWithState(page.state)
      assert.doesNotMatch(html, /PA-protected/, `${label}: draft text not rendered`)
      assert.equal(storageRaw(backing), raw, `${label}: record kept untouched`)
    }
    // (a) capability absent for the same verified identity
    await page.state.recheckWebSession() // #2
    await waitUntil(() => page.state.webState.value === 'ready' && page.state.webRecovery.value === null, 'capability absent ready')
    await hiddenEverywhere('capability absent')
    // (b) wrong key
    await page.state.recheckWebSession() // #3
    await waitUntil(() => page.state.webRecoveryError.value === true, 'wrong key rejected')
    await hiddenEverywhere('wrong key')
    // (c) wrong slot (grant slot differs from the protected input's slot)
    await page.state.recheckWebSession() // #4
    await waitUntil(() => page.state.webState.value === 'ready' && page.state.webSealState.value === 'failed', 'wrong slot locked out')
    await hiddenEverywhere('wrong slot')
    // (d) explicit expired grant -> locked state
    await page.state.recheckWebSession() // #5
    await waitUntil(() => page.state.webState.value === 'expired', 'expired grant locks')
    assert.equal(page.state.webErrorCode.value, 'WEB_RECOVERY_EXPIRED')
    await hiddenEverywhere('expired grant')
    // (e) explicit invalid grant -> locked state
    await page.state.recheckWebSession() // #6
    await waitUntil(() => page.state.webState.value === 'expired' && page.state.webErrorCode.value === 'WEB_RECOVERY_INVALID', 'invalid grant locks')
    await hiddenEverywhere('invalid grant')
    // (f) valid grant again: the protected input (draft + op + baseline) returns
    await page.state.recheckWebSession() // #7
    await waitUntil(() => page.state.webState.value === 'ready', 'valid again')
    await waitUntil(() => page.state.webDraft.value === 'PA-protected', 'protected draft recovered after valid grant')
    assert.equal(page.state.webOpNoInput.value, 'O1', 'original op number recovered')
    assert.equal(page.state.webBaselineInput.value, 3, 'original baseline recovered')
    assert.equal(page.state.webSealState.value, 'sealed')
    let ev = beforeUnloadEvent()
    fireWindow(page.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 0, 'recovered covered draft does not block leave')
  }
  // (15) choosing a draft requires a live (unexpired) authorization: after the
  // grant expires, adopt and save-as do nothing and no record is changed.
  {
    const backing = new Map()
    const locks = fakeWebLocks()
    const A = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    const B = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => A.state.webState.value === 'ready' && B.state.webState.value === 'ready', 'both ready')
    typeDraft(A.state, 'draft-A')
    A.state.webOpNoInput.value = 'O1'
    A.state.webBaselineInput.value = 1
    await A.state.webFlushSeal()
    typeDraft(B.state, 'draft-B')
    B.state.webOpNoInput.value = 'O2'
    B.state.webBaselineInput.value = 1
    await B.state.webFlushSeal()
    assert.equal(recordKeys(backing).length, 2)
    const C = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => C.state.webChooserDrafts.value.length === 2, 'C chooser')
    const entry = C.state.webChooserDrafts.value[0]
    const liveGrant = C.state.webRecovery.value
    assert.ok(liveGrant)
    liveGrant.expiresAt = Date.now() - 1 // expired before the timer fires
    const keysBefore = recordKeys(backing).length
    const rawBefore = recordKeys(backing).map((k) => backing.get(k)).join('|')
    C.state.adoptWebChooserDraft(entry)
    assert.equal(C.state.webState.value, 'expired', 'expired authorization locks instead of adopting')
    assert.equal(C.state.webDraft.value, '', 'expired authorization cannot adopt a draft')
    await C.state.saveAsWebChooserDraft(entry)
    assert.equal(recordKeys(backing).length, keysBefore, 'expired authorization cannot save-as')
    assert.equal(recordKeys(backing).map((k) => backing.get(k)).join('|'), rawBefore, 'records untouched')
  }
  // (16) storage read failure during re-verify: the protected draft stays
  // hidden and the record kept; after storage recovers a re-verify restores it.
  {
    const backing = new Map()
    const base = functionalStorage(backing)
    let failStorage = false
    const store = {
      getItem(k) {
        if (failStorage) throw new Error('blocked')
        return base.getItem(k)
      },
      setItem(k, v) {
        if (failStorage) throw new Error('blocked')
        base.setItem(k, v)
      },
      removeItem(k) {
        if (failStorage) throw new Error('blocked')
        base.removeItem(k)
      },
      key(i) {
        if (this !== store) throw new TypeError('Illegal invocation')
        return base.key(i)
      },
      get length() {
        return base.length
      },
    }
    const page = await mountWeb({
      script: [sessionRecovery(), sessionRecovery(), sessionRecovery()],
      localStorageMock: store,
      location: { origin: ORIGIN, protocol: 'http:', hostname: '127.0.0.1' },
    })
    await waitUntil(() => page.state.webState.value === 'ready', 'ready')
    typeDraft(page.state, 'PA-store-protected')
    await page.state.webFlushSeal()
    assert.equal(page.state.webSealState.value, 'sealed')
    const raw = storageRaw(backing)
    assert.ok(raw)
    failStorage = true
    await page.state.recheckWebSession() // #2: storage read fails
    await waitUntil(() => page.state.webRecoveryError.value === true, 'storage read failure')
    assert.equal(page.state.webDraft.value, '', 'protected draft hidden on storage failure')
    assert.equal(page.state.webSealState.value, 'failed')
    assert.equal(storageRaw(backing), raw, 'record kept untouched')
    failStorage = false
    await page.state.recheckWebSession() // #3: recovered
    await waitUntil(() => page.state.webDraft.value === 'PA-store-protected', 'protected draft returns after storage recovers')
    assert.equal(page.state.webSealState.value, 'sealed')
  }
  // (17) the temporary entry (?temporary=1) must NOT falsely show under an
  // explicitly expired authorization: it locks like the normal entry; a valid
  // re-verify then opens the temporary page (still zero storage).
  {
    const expired = sessionRecovery(IDENTITY_A, recoveryGrant(RKEY, KEY_B64, { expires_at: Date.now() - 1000 }))
    const tempLocks = fakeWebLocks()
    const page = await mountWeb({
      script: [expired, sessionRecovery()],
      localStorageMock: functionalStorage(new Map()),
      location: tempLocation,
      locks: tempLocks,
    })
    await waitUntil(() => page.state.webState.value === 'expired', 'temporary entry locks on expired authorization')
    assert.equal(page.state.webErrorCode.value, 'WEB_RECOVERY_EXPIRED')
    assert.equal(page.state.webDraft.value, '')
    let html = await renderAppWithState(page.state)
    assert.doesNotMatch(html, /data-d1="web-temporary-toggle"/)
    assert.match(html, /data-web-error="expired"/)
    await page.state.recheckWebSession() // valid session -> temporary ready
    await waitUntil(() => page.state.webState.value === 'ready' && page.state.webTemporaryMode.value === true, 'temporary ready after valid re-verify')
    assert.equal(page.state.webRecovery.value, null)
    html = await renderAppWithState(page.state)
    assert.match(html, /data-d1="web-temporary-toggle"/)
    assert.equal(page.storage.get, 0, 'temporary entry: zero storage reads')
    assert.equal(page.storage.set, 0, 'temporary entry: zero storage writes')
    assert.equal(tempLocks.calls, 0, 'temporary entry: zero lock requests')
  }
  // (18) a grant for ANOTHER slot must not reveal the protected draft, op or
  // baseline even when that slot has its own valid record, and must not drop
  // or overwrite either ciphertext; the original slot's grant recovers it.
  {
    const backing = new Map()
    const locks = fakeWebLocks()
    const slotA = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => slotA.state.webState.value === 'ready', 'slot A ready')
    typeDraft(slotA.state, 'slotA-sealed')
    slotA.state.webOpNoInput.value = 'O9'
    slotA.state.webBaselineInput.value = 2
    await slotA.state.webFlushSeal()
    assert.equal(slotA.state.webSealState.value, 'sealed')
    const slotB = await mountRecovery({ script: [sessionRecovery(IDENTITY_A, recoveryGrant(RKEY_B))], backing, locks })
    await waitUntil(() => slotB.state.webState.value === 'ready', 'slot B ready')
    typeDraft(slotB.state, 'slotB-own')
    await slotB.state.webFlushSeal()
    assert.equal(recordKeys(backing, RKEY).length, 1)
    assert.equal(recordKeys(backing, RKEY_B).length, 1)
    const snapshot = new Map(backing)
    const page = await mountRecovery({
      script: [
        sessionRecovery(), // #1 original slot
        sessionRecovery(IDENTITY_A, recoveryGrant(RKEY_B)), // #2 wrong slot with its own valid record
        sessionRecovery(), // #3 original slot again
      ],
      backing,
      locks,
    })
    await waitUntil(() => page.state.webDraft.value === 'slotA-sealed', 'original slot record restored')
    typeDraft(page.state, 'slotA-newer')
    assert.equal(page.state.webSealState.value, 'sealing')
    await page.state.recheckWebSession() // #2
    await waitUntil(() => page.state.webState.value === 'ready' && page.state.webSealState.value === 'failed', 'wrong slot refused')
    assert.equal(page.state.webDraft.value, '', 'wrong slot: protected draft hidden')
    assert.equal(page.state.webOpNoInput.value, '', 'wrong slot: protected op number hidden')
    assert.equal(page.state.webBaselineInput.value, 1, 'wrong slot: protected baseline hidden')
    assert.equal(page.state.webRecoveryError.value, true)
    const html = await renderAppWithState(page.state)
    assert.doesNotMatch(html, /slotA-newer|slotA-sealed|slotB-own/)
    assert.equal(backing.size, snapshot.size, 'wrong slot: records not added/removed')
    for (const [k, v] of snapshot) assert.equal(backing.get(k), v, `wrong slot: ${k} untouched`)
    await page.state.recheckWebSession() // #3
    await waitUntil(() => page.state.webDraft.value === 'slotA-newer', 'original slot recovers protected input')
    assert.equal(page.state.webOpNoInput.value, 'O9')
    assert.equal(page.state.webBaselineInput.value, 2)
    assert.equal(page.state.webRecoveryError.value, false)
    await page.state.webFlushSeal()
    await waitUntil(() => page.state.webSealState.value === 'sealed', 'original slot input re-sealed')
    assert.equal(page.state.webSealState.value, 'sealed')
  }
  // (19) real-Chrome stale localStorage mirror: two tabs share one landed base
  // record; both lock requests wait behind an external lock.  Per-record writer
  // ownership (Web Locks, derived from the SAME original record) makes one
  // writer update base and the contender write a FRESH independent rid by
  // construction — no storage-event repair and no stale-cache overwrite.  Both
  // drafts (with original numbers/baselines) are already on disk the moment
  // the two locks finish, even if caches stay stale and no event is delivered.
  {
    const mirrorStorage = (cache, shared) => {
      const store = {
        getItem(k) {
          if (this !== store) throw new TypeError('Illegal invocation')
          return cache.has(k) ? cache.get(k) : null
        },
        setItem(k, v) {
          if (this !== store) throw new TypeError('Illegal invocation')
          cache.set(k, String(v))
          shared.set(k, String(v))
        },
        removeItem(k) {
          if (this !== store) throw new TypeError('Illegal invocation')
          cache.delete(k)
          shared.delete(k)
        },
        key(i) {
          if (this !== store) throw new TypeError('Illegal invocation')
          return Array.from(cache.keys())[i] ?? null
        },
        get length() {
          if (this !== store) throw new TypeError('Illegal invocation')
          return cache.size
        },
      }
      return store
    }
    const backing = new Map()
    const locks = fakeWebLocks()
    const slotKey = `kgm.p2a.recovery.v1.${RKEY}`
    const lockName = `kgm.p2a.recovery.lock.v1.${RKEY}`
    const seed = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => seed.state.webState.value === 'ready', 'seed ready')
    typeDraft(seed.state, 'shared-body')
    await seed.state.webFlushSeal()
    const baseRaw = storageRaw(backing)
    assert.ok(baseRaw)
    const cache1 = new Map(backing)
    const cache2 = new Map(backing)
    const tab1 = await mountWeb({
      script: [sessionRecovery()],
      localStorageMock: mirrorStorage(cache1, backing),
      location: { origin: ORIGIN, protocol: 'http:', hostname: '127.0.0.1' },
      locks,
    })
    const tab2 = await mountWeb({
      script: [sessionRecovery()],
      localStorageMock: mirrorStorage(cache2, backing),
      location: { origin: ORIGIN, protocol: 'http:', hostname: '127.0.0.1' },
      locks,
    })
    await waitUntil(() => tab1.state.webDraft.value === 'shared-body' && tab1.state.webSealState.value === 'sealed', 'tab1 restored')
    await waitUntil(() => tab2.state.webDraft.value === 'shared-body' && tab2.state.webSealState.value === 'sealed', 'tab2 restored')
    tab1.state.updateWebOpNo({ target: { value: 'O11' } })
    tab1.state.updateWebBaseline({ target: { value: '3' } })
    tab2.state.updateWebOpNo({ target: { value: 'O22' } })
    tab2.state.updateWebBaseline({ target: { value: '4' } })
    typeDraft(tab1.state, 'shared-body')
    typeDraft(tab2.state, 'shared-body')
    const globalBefore = locks.requests.filter((r) => r.name === lockName).length
    const release = locks.hold(lockName)
    const f1 = tab1.state.webFlushSeal()
    const f2 = tab2.state.webFlushSeal()
    await waitUntil(() => locks.queued(lockName) === 2, 'both mirrored tabs queued on the original global lock')
    assert.equal(storageRaw(backing), baseRaw, 'nothing lands while the external lock is held')
    assert.equal(
      locks.requests.filter((r) => r.name === lockName).length - globalBefore,
      2,
      'both concurrent tabs still queue on the SAME original global lock name',
    )
    release()
    await Promise.all([f1, f2])
    // NO storage event has been delivered here; both writes must already have
    // landed on distinct keys from write time.
    assert.equal(recordKeys(backing).length, 2, 'both concurrent writes land as independent records without storage-event repair')
    assert.notEqual(storageRaw(backing), baseRaw, 'one writer updated the shared base record')
    const diskRaws = recordKeys(backing).map((k) => backing.get(k))
    assert.equal(new Set(diskRaws).size, 2)
    assert.equal(tab1.state.webSealState.value, 'sealed')
    assert.equal(tab2.state.webSealState.value, 'sealed')
    assert.equal(tab1.state.webDraft.value, 'shared-body')
    assert.equal(tab2.state.webDraft.value, 'shared-body')
    let ev = beforeUnloadEvent()
    fireWindow(tab1.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 0, 'tab1 input is covered')
    ev = beforeUnloadEvent()
    fireWindow(tab2.harness, 'beforeunload', ev)
    assert.equal(ev.prevented, 0, 'tab2 input is covered')
    // Peer events arriving later never make either unedited tab write again.
    fireWindow(tab1.harness, 'storage', { key: recordKeys(backing)[0], newValue: backing.get(recordKeys(backing)[0]) })
    fireWindow(tab2.harness, 'storage', { key: recordKeys(backing)[1], newValue: backing.get(recordKeys(backing)[1]) })
    fireWindow(tab1.harness, 'storage', { key: slotKey, newValue: storageRaw(backing) })
    await new Promise((r) => setTimeout(r, 20))
    assert.equal(recordKeys(backing).length, 2, 'peer storage events never trigger extra writes/records')
    assert.equal(tab1.state.webSealState.value, 'sealed')
    assert.equal(tab2.state.webSealState.value, 'sealed')
    const cold = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => cold.state.webChooserDrafts.value.length === 2, 'cold reopen lists both concurrent drafts')
    const entries = cold.state.webChooserDrafts.value
    const e1 = entries.find((d) => d.opNo === 'O11')
    const e2 = entries.find((d) => d.opNo === 'O22')
    assert.ok(e1 && e2, 'both original numbers survive cold open')
    assert.equal(e1.baseline, 3)
    assert.equal(e2.baseline, 4)
    assert.ok(entries.every((d) => d.draft === 'shared-body'))
    cold.state.adoptWebChooserDraft(e1)
    assert.equal(cold.state.webOpNoInput.value, 'O11')
    assert.equal(cold.state.webBaselineInput.value, 3)
  }
  // (20) an UNEDITED viewer tab on the old key must not re-land an old-key
  // duplicate when another tab does normal same-O1 key rotation/re-seal:
  // rotation keeps exactly ONE ciphertext; zero old-key writes from the viewer.
  {
    const backing = new Map()
    const locks = fakeWebLocks()
    const slotKey = `kgm.p2a.recovery.v1.${RKEY}`
    const seed = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => seed.state.webState.value === 'ready', 'seed ready')
    seed.state.updateWebOpNo({ target: { value: 'O1' } })
    typeDraft(seed.state, 'rot-shared')
    await seed.state.webFlushSeal()
    const rawOld = storageRaw(backing)
    assert.ok(rawOld)
    const viewer = await mountRecovery({ script: [sessionRecovery()], backing, locks })
    await waitUntil(() => viewer.state.webDraft.value === 'rot-shared' && viewer.state.webSealState.value === 'sealed', 'viewer restored old-key record')
    const rotGrant = sessionRecovery(IDENTITY_A, recoveryGrant(RKEY, KEY2_B64, { old_key_b64: KEY_B64 }))
    const rotator = await mountRecovery({ script: [rotGrant], backing, locks })
    await waitUntil(() => rotator.state.webDraft.value === 'rot-shared' && rotator.state.webSealState.value === 'sealed', 'rotator restored and re-encrypted')
    const rawNew = storageRaw(backing)
    assert.ok(rawNew)
    assert.notEqual(rawNew, rawOld, 'rotation re-encrypted the base record in place')
    assert.equal(recordKeys(backing).length, 1, 'rotation keeps exactly one ciphertext')
    // Chrome delivers the rotation storage event to the unedited viewer.
    fireWindow(viewer.harness, 'storage', { key: slotKey, newValue: rawNew })
    await new Promise((r) => setTimeout(r, 20))
    assert.equal(recordKeys(backing).length, 1, 'unedited viewer never writes an old-key duplicate on rotation')
    assert.equal(storageRaw(backing), rawNew, 'rotated ciphertext untouched')
    assert.equal(viewer.state.webDraft.value, 'rot-shared')
    let vev = beforeUnloadEvent()
    fireWindow(viewer.harness, 'beforeunload', vev)
    assert.equal(vev.prevented, 1, 'old-key viewer stays guarded, never auto-claims/duplicates')
    const after = await mountRecovery({ script: [sessionRecovery(IDENTITY_A, recoveryGrant(RKEY, KEY2_B64))], backing, locks })
    await waitUntil(() => after.state.webDraft.value === 'rot-shared' && after.state.webSealState.value === 'sealed', 'new key alone recovers the single rotated draft')
    assert.equal(recordKeys(backing).length, 1)
  }

  ok('recovery plan B round 5: expires_at locks/re-verify, 401/403/page-lock hide+keep, key rotation verify-then-replace, temporary mode zero storage/locks + new-page entry + no carry/auto-persist, protected input never refilled before verified (absent/wrong-key/wrong-slot/expired/invalid/storage-fail), chooser adopt/save-as (grant-live checked; pending never save-as/re-sent), multi-draft adopt/save-as, storage-event-stable expected raw, five save prompts (saved never from fingerprint)')
}

// ---------------------------------------------------------------------------
// Desktop runtime: loopback-only entry, missing token, late response epoch
// ---------------------------------------------------------------------------

function desktopHost(overrides = {}) {
  const calls = []
  return {
    calls,
    api: {
      get_bootstrap: async () => ({
        bridge_protocol: 1,
        launch_token: 'launch-token-1',
        page_ticket: 'ticket-1',
      }),
      page_ready: async () => ({ accepted: true }),
      page_business_ready: async () => ({ accepted: true }),
      set_page_busy: async () => ({ accepted: true }),
      get_ui_state: async () => ({ setup_guide_seen: true, setup_services_seen: true }),
      ...overrides,
    },
  }
}

async function testDesktopLoopbackAndMissingToken() {
  // non-loopback location is refused before any host handshake
  {
    const harness = new Harness()
    const host = desktopHost()
    harness.window.pywebview = { api: host.api }
    harness.window.location = { hostname: 'evil.example', protocol: 'https:' }
    const { state } = harness.setup('App.vue', {})
    harness.runMounted()
    await waitUntil(() => state.bootState.value === 'error', 'non-loopback refused')
    assert.match(state.bootError.value, /回环/)
    assert.equal(state.webRuntime, false)
  }
  // loopback page with bootstrap lacking the launch token is refused
  {
    const harness = new Harness()
    const host = desktopHost({
      get_bootstrap: async () => ({ bridge_protocol: 1 }),
    })
    harness.window.pywebview = { api: host.api }
    harness.window.location = { hostname: '127.0.0.1', protocol: 'http:' }
    const { state } = harness.setup('App.vue', {})
    harness.runMounted()
    await waitUntil(() => state.bootState.value === 'error', 'missing token refused')
    assert.match(state.bootError.value, /令牌缺失/)
    const client = harness.requireFrom('./client')
    assert.equal(client.hasSessionToken(), false)
  }
  ok('desktop: non-loopback location and missing launch token are refused')
}

async function testClientLateResponseEpoch() {
  const harness = new Harness()
  const pending = deferred()
  const log = []
  harness.fetchImpl = (url, options = {}) => {
    log.push({ url: String(url), headerNames: Object.keys(options.headers || {}), mode: options.mode })
    return pending.promise
  }
  const client = harness.requireFrom('./client')
  client.setSessionToken('token-epoch-1')
  const first = client.apiGet('/api/local/daily-plans/x')
  // session switches while the request is in flight -> epoch moves
  client.setSessionToken('token-epoch-2')
  pending.resolve(await jsonResponse({ status: 200, body: { ok: true, version: 2 } }))
  await assert.rejects(first, (err) => {
    assert.equal(err.code, 'STALE_SESSION_EPOCH')
    assert.equal(err.status, 0)
    assert.equal(client.isStaleSessionError(err), true)
    return true
  })
  assert.equal(log[0].url, '/api/local/daily-plans/x')
  assert.equal(log[0].mode, 'same-origin')
  assert.ok(log[0].headerNames.includes('X-App-Session'))
  // a response within the same epoch still succeeds
  harness.fetchImpl = () => jsonResponse({ status: 200, body: { ok: true } })
  const fine = await client.apiGet('/api/local/context')
  assert.deepEqual(fine, { ok: true })
  // unknown receipt: transport error and unparseable 2xx are status 0, never success
  harness.fetchImpl = () => Promise.reject(new Error('offline'))
  await assert.rejects(client.apiGet('/api/local/x'), (err) => err.status === 0 && !client.isStaleSessionError(err))
  harness.fetchImpl = () => jsonResponse({ status: 200, rawJsonError: true })
  await assert.rejects(client.apiPost('/api/local/x', {}), (err) => err.status === 0)
  ok('desktop: late response after session epoch change is discarded; unknown receipt stays status 0')
}

async function testCloseFailureAndCancelKeepRecovery() {
  const harness = new Harness()
  const bridge = harness.requireFrom('./bridge')
  // close outcome resolution: lost reply/timeout stays frozen, never unlocked
  assert.equal(bridge.resolveCloseOutcome(null, null), 'unconfirmed')
  assert.equal(bridge.resolveCloseOutcome({ accepted: true }, null), 'unconfirmed')
  assert.equal(bridge.resolveCloseOutcome({ state: 'pending' }, null), 'pending')
  assert.equal(bridge.resolveCloseOutcome({ state: 'closing' }, { state: 'closing' }), 'closing')
  assert.equal(bridge.resolveCloseOutcome({ state: 'canceled' }, { state: 'closing' }), 'closing')
  assert.equal(bridge.resolveCloseOutcome({ state: 'canceled' }, null), 'canceled')
  // authoritative close cancel: in-flight save result is kept, action never runs
  const leave = harness.requireFrom('./leave')
  const saveGate = deferred()
  let actionRuns = 0
  let dirty = true
  const coordinator = new leave.LeaveCoordinator({
    isDirty: () => dirty,
    identity: () => 'plan-1+3',
    saveCurrent: async () => {
      const outcome = await saveGate.promise
      dirty = false
      return outcome
    },
  })
  const leaving = coordinator.requestLeave({
    kind: 'close',
    closeRequestId: 'close-9',
    run: async () => {
      actionRuns += 1
      return 'left'
    },
  })
  assert.equal(coordinator.cancelClose('close-9'), true)
  saveGate.resolve('saved')
  assert.equal(await leaving, 'stayed')
  assert.equal(actionRuns, 0, 'cancelled close must never run its action')
  assert.equal(coordinator.isBusy(), false)
  // the saved result is not lost: a fresh leave now finds the editor clean and runs
  const clean = await coordinator.requestLeave({
    kind: 'date',
    target_key: '2026-10-20',
    run: async () => {
      actionRuns += 1
      return 'left'
    },
  })
  assert.equal(clean, 'left')
  assert.equal(actionRuns, 1)
  // failed / conflicted / indeterminate saves all keep the page; no retry, no action
  for (const outcome of ['conflict', 'failed', 'indeterminate']) {
    let saveCalls = 0
    let ran = 0
    const blocked = new leave.LeaveCoordinator({
      isDirty: () => true,
      identity: () => 'plan-1+4',
      saveCurrent: async () => {
        saveCalls += 1
        return outcome
      },
    })
    const stay = await blocked.requestLeave({
      kind: 'date',
      target_key: `2026-10-2${outcome.length % 10}`,
      run: async () => {
        ran += 1
        return 'left'
      },
    })
    assert.equal(stay, 'stayed', `${outcome} keeps the page`)
    assert.equal(saveCalls, 1, `${outcome} is not retried`)
    assert.equal(ran, 0, `${outcome} never runs the leave action`)
    assert.equal(blocked.isBusy(), false)
  }
  ok('close: unconfirmed stays frozen; authoritative cancel keeps save result and never runs the action')
}

// Ordered transaction fault driver. Each tab keeps its stale chooser while the
// authoritative transaction sees the last committed value. Chrome is covered
// separately, including strict durability and termination of all processes.
function gardenTransactions(storeName = 'sealed') {
  const values = new Map()
  const db = {
    values, fail: false, hold: null,
    open() {
      const req = { result: db }
      queueMicrotask(() => req.onsuccess())
      return req
    },
    close() {},
    transaction(name, mode, options) {
      assert.equal(name, storeName)
      assert.equal(mode, 'readwrite')
      assert.equal(options.durability, 'strict')
      const reads = []
      const writes = new Map()
      const tx = {
        abort() { tx.aborted = true },
        objectStore: () => ({
          get(k) {
            const req = { k }
            reads.push(req)
            return req
          },
          put(v, k) { writes.set(k, structuredClone(v)) },
          add(v, k) {
            assert.equal(values.has(k), false)
            writes.set(k, structuredClone(v))
          },
        }),
      }
      queueMicrotask(async () => {
        if (db.hold) await db.hold.promise
        for (const req of reads) {
          req.result = structuredClone(values.get(req.k))
          req.onsuccess?.()
        }
        if (tx.aborted || (db.fail && writes.size)) { tx.onabort(); return }
        for (const [key, value] of writes) values.set(key, value)
        tx.oncomplete()
      })
      return tx
    },
  }
  return db
}

async function testGardenTransactions() {
  const db = gardenTransactions()
  const device = gardenTransactions('keys')
  const auth = { authenticated: true, boundary: 'kindergarten', identity: IDENTITY_A,
    device_key_id: 'e'.repeat(64),
    slot: 'a'.repeat(32), guard: 'b'.repeat(64), plan_id: 'c'.repeat(32),
    head: 3, expires_at: Date.now()+60000, key_version: 1, rotation_id: null }
  const grant = { ...auth, alg: 'A256GCM', source_generations: [7],
    key_b64: Buffer.from(crypto.getRandomValues(new Uint8Array(32))).toString('base64') }
  const calls = []
  const material = crypto.getRandomValues(new Uint8Array(32))
  const indexedDB = { open: name => name === 'kg-device' ? device.open() : db.open() }
  let authenticated = false
  let challenge = ''
  let registrations = 0
  let receipt
  let correct = false
  const pages = []
  async function page(search = '', expectLocked = false) {
    const h = await mountWeb({ indexedDB, localStorageMock: functionalStorage(),
      location: { protocol: 'https:', hostname: 'garden.test', origin: 'https://garden.test', search },
      fetchImpl: async (url, options) => {
        calls.push({ url, ...options })
        if (url === '/api/web/session') return jsonResponse(authenticated
          ? { status: 200, body: auth } : { status: 401, body: { boundary: 'kindergarten' } })
        if (url.endsWith('/device/new')) {
          registrations++
          return jsonResponse({ status: 200, body: {
            key_id: auth.device_key_id, material: Buffer.from(material).toString('base64'),
          } })
        }
        if (url.endsWith('/device/challenge')) {
          challenge = Buffer.from(crypto.getRandomValues(new Uint8Array(32))).toString('hex')
          return jsonResponse({ status: 200, body: { nonce: challenge } })
        }
        if (url.endsWith('/login') || url.endsWith('/authorize')) {
          const signed = JSON.parse(options.body).device_signature
          assert.equal(signed.nonce, challenge)
          assert.equal(device.values.get('browser').key.extractable, false)
          const key = await crypto.subtle.importKey('raw', material, { name: 'HMAC', hash: 'SHA-256' }, false, ['verify'])
          assert.ok(await crypto.subtle.verify('HMAC', key, Buffer.from(signed.signature, 'hex'),
            new TextEncoder().encode('p26-proof-v1:' + challenge)))
          challenge = ''
          if (url.endsWith('/login')) {
            authenticated = true
            return jsonResponse({ status: 200, body: auth })
          }
        }
        if (url.endsWith('/authorize')) return jsonResponse({ status: 200, body: grant })
        if (url.endsWith('/versions')) {
          receipt = { ...JSON.parse(options.body), status: 'matched', version: 4, result_version: 4 }
          auth.head = 4
          throw new Error('lost response')
        }
        if (url.endsWith('/O11')) return jsonResponse({ status: 200, body: receipt })
        if (url.endsWith('/versions/4')) return jsonResponse({ status: 200,
          body: { ...receipt, body: correct ? receipt.body : '错配正文' } })
        throw new Error('unexpected request')
      } })
    pages.push(h)
    const g = h.state.garden
    if (!authenticated) {
      await waitUntil(() => g.ui.value.enabled, 'login form')
      Object.assign(g.ui.value, { teacher: IDENTITY_A.teacher, password: 'fixture',
        pairing: registrations ? '' : 'initial' })
      await g.login()
    }
    if (expectLocked) {
      await waitUntil(() => !g.ui.value.busy && !!g.ui.value.notice, 'fail closed without device key')
      assert.equal(g.ui.value.ready, false)
      assert.equal(g.ui.value.temporary, false)
      assert.equal(g.ui.value.choices.length, 0)
    } else await waitUntil(() => g.ui.value.ready, 'garden authorization')
    return g
  }
  const type = (g, draft, op_no, baseline) => {
    Object.assign(g.ui.value.input, { draft, op_no, baseline })
    g.edit()
  }
  const staged = g => waitUntil(() => g.ui.value.state === 'staged', 'durable draft')
  try {
    const a = await page()
    const b = await page()
    type(a, '同文甲', 'O11', 3)
    await staged(a)
    assert.equal(b.ui.value.choices.length, 0)
    type(b, '同文甲', 'O22', 4)
    await staged(b)
    assert.equal(db.values.get(auth.slot).rows.length, 2)
    assert.equal(JSON.stringify([...db.values]).includes('同文甲'), false)
    assert.equal(calls.some(x => x.body?.includes('同文甲')), false)
    for (const h of pages.splice(0)) h.harness.unmount()
    authenticated = false
    auth.identity = { ...IDENTITY_A, session_generation: 8 }
    grant.identity = auth.identity
    grant.source_generations = [7, 8]
    const cold = await page()
    assert.equal(registrations, 1)
    assert.equal(calls.filter(c => c.url.endsWith('/login')).length, 2)
    assert.ok(db.values.get(auth.slot).rows.every(row => row.generation === 8))
    assert.deepEqual(Array.from(cold.ui.value.choices, v => [v.draft, v.op_no, v.baseline]),
      [['同文甲', 'O11', 3], ['同文甲', 'O22', 4]])
    cold.choose(cold.ui.value.choices[0], false)
    await cold.submit()
    assert.equal(cold.ui.value.state, 'unconfirmed')
    await cold.submit(true)
    assert.equal(cold.ui.value.state, 'unconfirmed')
    correct = true
    await cold.submit(true)
    assert.equal(cold.ui.value.state, 'saved')
    assert.equal(calls.filter(x => x.url.endsWith('/versions')).length, 1)
    const fail = await page()
    db.fail = true
    type(fail, '未落盘', 'O33', 5)
    await waitUntil(() => fail.ui.value.notice.includes('暂存失败'), 'quota veto')
    assert.equal(fail.ui.value.risk, true)
    assert.equal(fail.ui.value.state, 'unsaved')
    const before = JSON.stringify([...db.values])
    const temp = await page('?temporary=1')
    type(temp, '公共输入', 'O44', 5)
    await temp.submit()
    assert.equal(temp.ui.value.risk, true)
    assert.equal(JSON.stringify([...db.values]), before)
    assert.equal(calls.some(x => x.body?.includes('公共输入')), false)
    db.fail = false
    db.hold = deferred()
    const pending = fail.submit()
    fail.dispose()
    db.hold.resolve()
    await pending
    assert.equal(JSON.stringify([...db.values]), before)
    assert.equal(calls.filter(x => x.url.endsWith('/versions')).length, 1)
    device.values.delete('browser')
    const prior = calls.filter(x => x.url.endsWith('/authorize')).length
    await page('', true)
    assert.equal(calls.filter(x => x.url.endsWith('/authorize')).length, prior)
    authenticated = false
    await page('', true)
    assert.equal(registrations, 1, 'missing key must not silently re-pair')
    assert.equal(calls.filter(x => x.url.endsWith('/login')).length, 2)
    assert.equal(JSON.stringify([...db.values]), before)
  } finally { for (const h of pages) h.harness.unmount() }
  ok('garden: staggered stale pages, cold originals, lost answer, body check, quota and late write')
}

async function testProtectedCopyLeave() {
  const calls = []
  const response = deferred()
  const session = { ticket: 'page-A', identity: IDENTITY_A, versions: [],
    expires_at: Date.now() + 60000, baseline: 3 }
  const harness = new Harness({ fetchImpl: async (url, options) => {
    calls.push([url, options.body])
    if (url.endsWith('/entry')) return jsonResponse({ status: 200, body: { page: 'one' } })
    if (url.endsWith('/login')) return jsonResponse({ status: 200, body: session })
    if (url.endsWith('/save')) return jsonResponse('network-error')
    if (url.endsWith('/upload')) return response.promise
    throw new Error('unexpected copy request')
  } })
  const client = harness.requireFrom('./client')
  client.setSessionToken('launch')
  const { state } = harness.setup('App.vue')
  state.copyEnabled.value = true
  state.copyTeacher.value = 'A'
  state.copyPassword.value = 'fixture'
  try {
    await state.copyAction('login')
    assert.equal(state.copySession.value.ticket, session.ticket)
    state.copyBody.value = '保留本机输入'
    await state.copyAction('save')
    assert.equal(state.copyDirty.value, true)
    assert.equal(state.currentBlockingDraft().kind, 'material')
    await state.copyAction('logout')
    assert.equal(calls.length, 3)
    assert.equal(state.copyBody.value, '保留本机输入')
    state.copySession.value.versions.push({ local_version: 1, body: '保留本机输入',
      op_no: 'O11', baseline: 3, status: 'pending' })
    const upload = state.copyAction('upload')
    assert.equal(state.copyBusy.value, true)
    state.lockCopy('退出')
    response.resolve(await jsonResponse({ status: 200, body: session }))
    await upload
    assert.equal(state.copySession.value, null)
    assert.equal(state.copyBody.value, '')
    assert.equal(state.copyNotice.value, '退出')
  } finally { state.lockCopy('结束') }
  ok('Windows: failed save blocks leave and logout, late upload cannot reopen locked copy')
}

async function main() {
  await testWebNoBridgeRealMount()
  await testWebFakeBridgeAndUrlIgnored()
  await testWebBoundaryRejections()
  await testWebUntrustedOriginRecheckZeroRequests()
  await testWebPendingRecheckHidesIdentityAndDraft()
  await testWebLateRedirectOrErrorDiscarded()
  await testWebRevokedLocksAndResumesInputs()
  await testWebIsolationKeys()
  await testWebOutOfOrderAndDraft()
  await testWebOriginAndRedirect()
  await testWebNeverTouchesLocalApisOrChannels()
  await testWebReopenAfterFailure()
  await testWebLeaveGuardBlocksUnsafeUnload()
  await testWebDesktopNotAffectedByLeaveGuard()
  await testWebPageHideAndPersistedPageshowReverify()
  await testWebNoSideEffectsNoFakeSave()
  await testWebRecoveryOffKeepsRound2()
  await testWebRecoveryAutoSealEnvelopeAndLeave()
  await testWebRecoverySubmitStrictAndUnknown()
  await testWebRecoveryColdOpenRestoreAndLookup()
  await testWebRecoveryWrongKeyTamperSlotsTabs()
  await testWebRecoverySubmitLandingDomainAndFailure()
  await testWebRecoveryCrossTabLocksAndStorage()
  await testWebRecoveryPlanBRound5()
  await testDesktopLoopbackAndMissingToken()
  await testClientLateResponseEpoch()
  await testCloseFailureAndCancelKeepRecovery()
  await testGardenTransactions()
  await testProtectedCopyLeave()
  console.log(`\nP2a entry tests: ${passed} groups ok`)
}

main().catch((err) => {
  console.error(err)
  process.exit(1)
})
