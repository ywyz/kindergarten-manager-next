/**
 * D3-U U1 UpdatePanel real-SFC checks (Vue template + in-memory renderer).
 * No install action may exist in U1; ready state must say download/verify only.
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

class Harness {
  constructor({ fetchImpl } = {}) {
    this.moduleCache = new Map()
    this.mounted = []
    this.unmounts = []
    this.window = {}
    this.fetchImpl = fetchImpl ?? (() => Promise.reject(new Error('no fetch')))
    this.message = () => undefined
    this.message.warning = () => undefined
    this.message.info = () => undefined
    this.message.error = () => undefined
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
      crypto: { randomUUID: () => 'uuid-test' },
      window: windowProxy,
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
    if (spec === 'element-plus') return { ElMessage: this.message }
    if (spec.endsWith('.vue')) return {}
    const base = path.resolve(path.dirname(fromFile), spec)
    for (const candidate of [base, `${base}.ts`, path.join(base, 'index.ts')]) {
      if (fs.existsSync(candidate) && fs.statSync(candidate).isFile()) {
        if (this.moduleCache.has(candidate)) return this.moduleCache.get(candidate)
        const source = fs.readFileSync(candidate, 'utf8')
        const exportsObject = this._evaluate(source, candidate)
        this.moduleCache.set(candidate, exportsObject)
        return exportsObject
      }
    }
    throw new Error(`cannot resolve ${spec} from ${fromFile}`)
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

  component(relativePath) {
    const file = path.join(d1Dir, relativePath)
    const source = fs.readFileSync(file, 'utf8')
    const { descriptor } = parse(source, { filename: file })
    const compiled = compileScript(descriptor, { id: relativePath, inlineTemplate: true }).content
    return this._evaluate(compiled, file).default
  }

  setup(relativePath, props = {}) {
    const component = this.component(relativePath)
    const emitted = []
    const state = component.setup(vue.reactive(props), {
      expose() {},
      emit: (...args) => emitted.push(args),
    })
    return { state, emitted }
  }

  runMounted() {
    for (const hook of this.mounted) hook()
  }

  unmount() {
    for (const hook of this.unmounts) hook()
  }
}

function createMiniDom() {
  const make = (type, extra = {}) => ({
    type,
    tag: null,
    text: '',
    props: {},
    children: [],
    parent: null,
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
    cloneNode: (node) => ({ ...node, props: { ...node.props } }),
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
      vue.h('div', { 'data-d1': attrs['data-d1'], beforeClose: props.beforeClose }, [
        slots.default?.(),
        slots.footer?.(),
      ])
  },
}

const DomAlertStub = {
  props: { title: String, type: String, closable: Boolean },
  setup(props, { attrs, slots }) {
    return () =>
      vue.h('div', { 'data-d1': attrs['data-d1'] }, [
        props.title ?? '',
        slots.default?.() ?? [],
      ])
  },
}

const DomTagStub = {
  setup(_props, { slots }) {
    return () => vue.h('span', {}, slots.default?.() ?? [])
  },
}

const DomRadioGroupStub = {
  props: { modelValue: String, disabled: Boolean },
  setup(props, { slots, attrs }) {
    return () =>
      vue.h(
        'div',
        { ...attrs, 'data-disabled': props.disabled ? 'true' : 'false' },
        slots.default?.() ?? [],
      )
  },
}

const DomRadioButtonStub = {
  props: { value: String, disabled: Boolean },
  setup(props, { slots, attrs }) {
    return () =>
      vue.h(
        'button',
        { ...attrs, disabled: !!props.disabled },
        slots.default?.() ?? [],
      )
  },
}

const DomProgressStub = {
  props: { percentage: Number, status: String },
  setup(props) {
    return () => vue.h('div', { 'data-progress': props.percentage ?? 0 })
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

function byButton(root, value) {
  return walkElements(root).find(
    (node) => node.tag === 'button' && node.props['data-d1'] === value,
  ) ?? null
}

async function settle(times = 5) {
  for (let i = 0; i < times; i += 1) await Promise.resolve()
  await new Promise((resolve) => setTimeout(resolve, 0))
  await vue.nextTick()
}

function deferred() {
  let resolve
  let reject
  const promise = new Promise((yes, no) => {
    resolve = yes
    reject = no
  })
  return { promise, resolve, reject }
}

async function waitUntil(condition, what = 'condition') {
  for (let i = 0; i < 1000; i += 1) {
    if (condition()) return
    await new Promise((resolve) => setTimeout(resolve, 2))
  }
  throw new Error(`timed out waiting for ${what}`)
}

function contextFixture() {
  return {
    status: 'ready',
    profile: { id: 'u1', display_name: '测试教师' },
    school_name: '测试园',
    class: { id: 'c1', name: '中一班', grade: 'middle' },
    term: { id: 't1', name: '学期', start_date: '2026-09-01', end_date: '2026-09-30' },
    calendar_revision: { id: 'r1', revision_no: 1 },
    config_version: 1,
    as_of_date: '2026-09-15',
    terms: [],
  }
}

function jsonResponse(body) {
  return { ok: true, status: 200, json: async () => body }
}

function status(overrides = {}) {  return {
    state: 'idle',
    reason: null,
    current: {
      app_id: 'kindergarten-manager-next',
      app_name: 'KindergartenManager',
      channel: 'stable',
      version: '0.1.0',
      build_id: 'build-current',
      package_format: 'pyinstaller-onedir-zip-v1',
      platform: 'windows',
      arch: 'x64',
      python: '3.14.7',
      database_revision: 'rev1',
    },
    target: null,
    progress: { downloaded: 0, total: 0, percent: 0 },
    release_notes: '',
    error_code: null,
    error_message: null,
    install_available: false,
    download_id: null,
    installed_channel: 'stable',
    check_channel: 'stable',
    available_channels: ['stable', 'preview'],
    channel_switch_available: true,
    channel_switch_error: null,
    ...overrides,
  }
}

const target = {
  app_id: 'kindergarten-manager-next',
  channel: 'stable',
  version: '0.2.0',
  build_id: 'build-target',
  platform: 'windows',
  arch: 'x64',
  package_format: 'pyinstaller-onedir-zip-v1',
  package_size: 2048,
  database_revision: 'rev2',
  release_notes: '第一行\n第二行',
  published_at: '2026-10-24T00:00:00Z',
}

function lastInstallFailure(overrides = {}) {
  return {
    plan_id: 'plan-failed-1',
    target_version: '0.2.0',
    status: 'failed',
    code: 'INSTALL_PACKAGE_PATH_TOO_LONG',
    updated_at: '2026-11-16T12:00:00Z',
    ...overrides,
  }
}

async function mountPanel(props = {}, api = null) {
  const harness = new Harness()
  if (api) harness.window.pywebview = { api }
  const component = harness.component('views/UpdatePanel.vue')
  const emitted = []
  const { root, ops } = createMiniDom()
  const renderer = vue.createRenderer(ops)
  const app = renderer.createApp({
    render: () =>
      vue.h(component, {
        open: true,
        status: status(),
        frozen: false,
        'onUpdate:open': (value) => emitted.push(['update:open', value]),
        onCheck: () => emitted.push(['check']),
        onDownload: () => emitted.push(['download']),
        onCancel: () => emitted.push(['cancel']),
        onRetry: () => emitted.push(['retry']),
        onInstall: () => emitted.push(['install']),
        onSwitchChannel: (channel) => emitted.push(['switch-channel', channel]),
        onRefresh: () => emitted.push(['refresh']),
        ...props,
      }),
  })
  app.component('el-dialog', DomDialogStub)
  app.component('el-button', DomButtonStub)
  app.component('el-alert', DomAlertStub)
  app.component('el-tag', DomTagStub)
  app.component('el-progress', DomProgressStub)
  app.component('el-radio-group', DomRadioGroupStub)
  app.component('el-radio-button', DomRadioButtonStub)
  const mountEl = { type: 'element', tag: 'div', text: '', props: {}, children: [], parent: null }
  app.mount(mountEl)
  harness.runMounted()
  await settle()
  return { mountEl, emitted, harness, app }
}

async function mountApp({ api, fetchImpl } = {}) {
  const harness = new Harness({
    fetchImpl:
      fetchImpl ??
      (async (url) => {
        const text = String(url)
        if (text.includes('/api/local/context')) return jsonResponse(contextFixture())
        if (
          text.includes('/api/local/ai/tasks') ||
          text.includes('/api/local/ai/observation-tasks')
        ) {
          return jsonResponse({ items: [], next_cursor: null })
        }
        return jsonResponse({})
      }),
  })
  harness.window.pywebview = { api }
  const built = harness.setup('App.vue')
  harness.runMounted()
  await waitUntil(() => Boolean(harness.window.__d1App), 'App test hook')
  await waitUntil(() => harness.window.__d1App.ready(), 'App bootstrap')
  return { harness, ...built }
}

async function testAppStartupCheckPromptsAvailable() {
  const calls = { check: 0, state: 0 }
  const api = {
    get_bootstrap: async () => ({ bridge_protocol: 1, launch_token: 'T' }),
    page_ready: async () => ({ accepted: true }),
    get_app_identity: async () => status().current,
    check_for_update: async () => {
      calls.check += 1
      return status({ state: 'checking' })
    },
    get_update_state: async () => {
      calls.state += 1
      return status({ state: 'available', target })
    },
  }
  const { harness } = await mountApp({ api })
  try {
    await waitUntil(
      () => harness.window.__d1App.updateOpen() === true,
      'startup update prompt',
    )
    assert.equal(harness.window.__d1App.updateState().state, 'available')
    assert.equal(calls.check, 1)
    assert.ok(calls.state >= 1)
    ok('update U1 App: startup checking -> available opens the prompt from background poll')
  } finally {
    harness.unmount()
  }
}

async function testSettingsCheckAlwaysChecksRemoteInline() {
  let checkCalls = 0
  const api = {
    get_bootstrap: async () => ({ bridge_protocol: 1, launch_token: 'T' }),
    page_ready: async () => ({ accepted: true }),
    get_app_identity: async () => status().current,
    get_update_state: async () => status({ state: 'up_to_date' }),
    check_for_update: async () => {
      checkCalls += 1
      return checkCalls === 1
        ? status({ state: 'up_to_date' })
        : status({ state: 'available', target })
    },
  }
  const { harness } = await mountApp({ api })
  const app = harness.window.__d1App
  try {
    await waitUntil(
      () => app.updateState()?.state === 'up_to_date',
      'startup up-to-date state',
    )
    assert.equal(checkCalls, 1, 'startup runs one discovery')
    assert.equal(app.updateOpen(), false)

    await app.checkUpdateInline()
    assert.equal(
      checkCalls,
      2,
      'a settings-tab check calls check_for_update even when the last state is up-to-date',
    )
    assert.equal(app.updateState().state, 'available')
    assert.equal(
      app.updateOpen(),
      false,
      'a settings-tab check renders inline and does not open the shared dialog',
    )
    ok('update settings: check always hits the host and stays in the tab')
  } finally {
    harness.unmount()
  }
}

async function testAppPromptsInstallFailureOncePerPlan() {
  let planId = 'plan-failed-1'
  let installCalls = 0
  let downloadCalls = 0
  const api = {
    get_bootstrap: async () => ({ bridge_protocol: 1, launch_token: 'T' }),
    page_ready: async () => ({ accepted: true }),
    get_app_identity: async () => status().current,
    check_for_update: async () =>
      status({
        state: 'idle',
        last_install_failure: lastInstallFailure({ plan_id: planId }),
      }),
    get_update_state: async () =>
      status({
        state: 'idle',
        last_install_failure: lastInstallFailure({ plan_id: planId }),
      }),
    start_update_download: async () => {
      downloadCalls += 1
      return status({ state: 'downloading', target })
    },
    install_update: async () => {
      installCalls += 1
      return { accepted: false, reason: 'UPDATE_INSTALL_UNAVAILABLE' }
    },
  }
  const { harness } = await mountApp({ api })
  const app = harness.window.__d1App
  try {
    await waitUntil(() => app.updateOpen() === true, 'failed install prompt')
    assert.equal(app.updateState().state, 'idle')
    assert.equal(app.updateState().last_install_failure.plan_id, 'plan-failed-1')
    assert.equal(installCalls, 0)
    assert.equal(downloadCalls, 0)

    app.closeUpdate()
    await settle()
    await app.refreshUpdate()
    await settle()
    assert.equal(app.updateOpen(), false, 'same plan must not reopen on refresh')

    planId = 'plan-failed-2'
    await app.refreshUpdate()
    await waitUntil(() => app.updateOpen() === true, 'new failed plan prompt')
    assert.equal(app.updateState().last_install_failure.plan_id, 'plan-failed-2')
    assert.equal(installCalls, 0)
    assert.equal(downloadCalls, 0)
    ok('update: failed-install digest prompts once per plan and never installs automatically')
  } finally {
    harness.unmount()
  }
}

async function testAppNetworkFailureKeepsLocalInstallFailure() {
  const api = {
    get_bootstrap: async () => ({ bridge_protocol: 1, launch_token: 'T' }),
    page_ready: async () => ({ accepted: true }),
    get_app_identity: async () => status().current,
    check_for_update: async () => {
      throw new Error('synthetic network failure')
    },
    get_update_state: async () =>
      status({
        state: 'idle',
        last_install_failure: lastInstallFailure({ plan_id: 'plan-local-failure' }),
      }),
  }
  const { harness } = await mountApp({ api })
  const app = harness.window.__d1App
  try {
    await waitUntil(() => app.updateOpen() === true, 'local failure after network error')
    assert.equal(app.updateState().state, 'failed')
    assert.equal(
      app.updateState().last_install_failure.plan_id,
      'plan-local-failure',
    )
    ok('update: a network check failure cannot hide the local install-failure digest')
  } finally {
    harness.unmount()
  }
}

async function testAppOrdinaryFailedCheckKeepsLocalDigest() {
  const api = {
    get_bootstrap: async () => ({ bridge_protocol: 1, launch_token: 'T' }),
    page_ready: async () => ({ accepted: true }),
    get_app_identity: async () => status().current,
    check_for_update: async () =>
      status({
        state: 'failed',
        reason: 'UPDATE_CHECK_FAILED',
        error_code: 'UPDATE_CHECK_FAILED',
        error_message: '检查更新失败',
      }),
    get_update_state: async () =>
      status({
        state: 'idle',
        last_install_failure: lastInstallFailure({ plan_id: 'plan-ordinary-failed' }),
      }),
  }
  const { harness } = await mountApp({ api })
  const app = harness.window.__d1App
  try {
    await waitUntil(() => app.updateState()?.state === 'failed', 'ordinary failed check')
    assert.equal(
      app.updateState().last_install_failure.plan_id,
      'plan-ordinary-failed',
    )
    assert.equal(app.updateOpen(), true)
    ok('update: an ordinary failed check without a digest cannot erase the local failure')
  } finally {
    harness.unmount()
  }
}

async function testAppDelayedCheckShowsLocalFailureFirst() {
  const checkGate = deferred()
  let checkCalls = 0
  const api = {
    get_bootstrap: async () => ({ bridge_protocol: 1, launch_token: 'T' }),
    page_ready: async () => ({ accepted: true }),
    get_app_identity: async () => status().current,
    check_for_update: () => {
      checkCalls += 1
      return checkGate.promise
    },
    get_update_state: async () =>
      status({
        state: 'idle',
        last_install_failure: lastInstallFailure({ plan_id: 'plan-deferred' }),
      }),
  }
  const { harness } = await mountApp({ api })
  const app = harness.window.__d1App
  try {
    await waitUntil(
      () => checkCalls === 1 && app.updateOpen() === true,
      'local failure before delayed discovery',
    )
    assert.equal(
      app.updateState().last_install_failure.plan_id,
      'plan-deferred',
    )
    app.closeUpdate()
    await settle()
    assert.equal(app.updateOpen(), false)
    checkGate.resolve(
      status({
        state: 'failed',
        reason: 'UPDATE_CHECK_FAILED',
        error_code: 'UPDATE_CHECK_FAILED',
        error_message: '检查更新失败',
      }),
    )
    await waitUntil(() => app.updateState()?.state === 'failed', 'delayed check')
    await settle()
    assert.equal(app.updateOpen(), false, 'same plan must not reopen after delayed check')
    assert.equal(app.updateState().last_install_failure.plan_id, 'plan-deferred')
    ok('update: local failure is visible before delayed discovery and is not re-prompted')
  } finally {
    harness.unmount()
  }
}

async function testAppExplicitNullClearsLocalFailure() {
  const api = {
    get_bootstrap: async () => ({ bridge_protocol: 1, launch_token: 'T' }),
    page_ready: async () => ({ accepted: true }),
    get_app_identity: async () => status().current,
    check_for_update: async () =>
      status({ state: 'up_to_date', last_install_failure: null }),
    get_update_state: async () =>
      status({
        state: 'idle',
        last_install_failure: lastInstallFailure({ plan_id: 'plan-cleared' }),
      }),
  }
  const { harness } = await mountApp({ api })
  const app = harness.window.__d1App
  try {
    await waitUntil(() => app.updateState()?.state === 'up_to_date', 'explicit null clear')
    assert.equal(app.updateState().last_install_failure, null)
    ok('update: an explicit null digest from the host clears the local failure')
  } finally {
    harness.unmount()
  }
}

async function testAppDoesNotPromptReachedFailureTarget() {
  const local = status({
    state: 'up_to_date',
    current: { ...status().current, version: '0.2.0' },
    last_install_failure: lastInstallFailure(),
  })
  const api = {
    get_bootstrap: async () => ({ bridge_protocol: 1, launch_token: 'T' }),
    page_ready: async () => ({ accepted: true }),
    get_app_identity: async () => local.current,
    check_for_update: async () => local,
    get_update_state: async () => local,
  }
  const { harness } = await mountApp({ api })
  const app = harness.window.__d1App
  try {
    await waitUntil(() => app.updateState()?.state === 'up_to_date', 'up to date')
    await settle()
    assert.equal(app.updateOpen(), false)
    ok('update: a failure target already reached does not prompt as a current failure')
  } finally {
    harness.unmount()
  }
}

async function testAppStartupKeepsPollingThroughMetadataChecking() {
  const polls = []
  let checkCalls = 0
  let downloadCalls = 0
  const api = {
    get_bootstrap: async () => ({ bridge_protocol: 1, launch_token: 'T' }),
    page_ready: async () => ({ accepted: true }),
    get_app_identity: async () => status().current,
    check_for_update: async () => {
      checkCalls += 1
      return status({ state: 'checking' })
    },
    get_update_state: () => {
      if (!polls.length && checkCalls === 0) {
        // The new startup path reads the authoritative local snapshot before
        // starting discovery; this is not a poll response.
        return status({ state: 'idle' })
      }
      const pending = deferred()
      polls.push(pending)
      return pending.promise
    },
    start_update_download: async () => {
      downloadCalls += 1
      return status({ state: 'downloading', target })
    },
  }
  const { harness } = await mountApp({ api })
  const app = harness.window.__d1App
  try {
    await waitUntil(() => checkCalls === 1 && polls.length >= 1, 'initial checking poll')
    assert.equal(app.updateState().state, 'checking')
    assert.equal(app.updateOpen(), false)
    polls[0].resolve(status({ state: 'checking', target, download_available: false }))
    await waitUntil(() => polls.length >= 2, 'poll after metadata-only checking')
    assert.equal(app.updateState().state, 'checking')
    assert.equal(app.updateOpen(), false)
    polls[1].resolve(status({ state: 'available', target, download_available: true }))
    await waitUntil(() => app.updateState()?.state === 'available', 'verified available')
    assert.equal(app.updateOpen(), true)
    assert.equal(app.updateState().download_available, true)
    await app.downloadUpdate()
    assert.equal(downloadCalls, 1)
    assert.equal(app.updateState().state, 'downloading')
    ok('update U1 App: startup metadata-only checking keeps polling and opens verified download')
  } finally {
    harness.unmount()
  }
}

async function testAppPanelCloseKeepsPollingInFlight() {
  const calls = { state: 0 }
  const api = {
    get_bootstrap: async () => ({ bridge_protocol: 1, launch_token: 'T' }),
    page_ready: async () => ({ accepted: true }),
    get_app_identity: async () => status().current,
    check_for_update: async () => status({ state: 'available', target }),
    start_update_download: async () =>
      status({
        state: 'downloading',
        target,
        progress: { downloaded: 100, total: 2048, percent: 4 },
      }),
    get_update_state: async () => {
      calls.state += 1
      if (calls.state === 1) {
        // Authoritative local read before discovery.
        return status({ state: 'idle' })
      }
      if (calls.state === 2) {
        return status({
          state: 'downloading',
          target,
          progress: { downloaded: 100, total: 2048, percent: 4 },
        })
      }
      return status({
        state: 'ready',
        target,
        progress: { downloaded: 2048, total: 2048, percent: 100 },
      })
    },
  }
  const { harness } = await mountApp({ api })
  try {
    await waitUntil(
      () => harness.window.__d1App.updateOpen() === true,
      'startup available',
    )
    await harness.window.__d1App.downloadUpdate()
    // Close the panel while the download/poll is still in flight.
    harness.window.__d1App.closeUpdate()
    await waitUntil(
      () => harness.window.__d1App.updateState()?.state === 'ready',
      'ready after panel close',
    )
    assert.ok(calls.state >= 2)
    ok('update U1 App: in-flight download polling continues after panel close')
  } finally {
    harness.unmount()
  }
}

async function testAppUnmountIgnoresLateCheck() {
  const gate = deferred()
  const api = {
    get_bootstrap: async () => ({ bridge_protocol: 1, launch_token: 'T' }),
    page_ready: async () => ({ accepted: true }),
    get_app_identity: async () => status().current,
    check_for_update: () => gate.promise,
    get_update_state: async () => status({ state: 'checking' }),
  }
  const { harness } = await mountApp({ api })
  const app = harness.window.__d1App
  await waitUntil(() => app.updateState() === null || app.updateState()?.state === 'checking', 'checking')
  harness.unmount()
  gate.resolve(status({ state: 'available', target }))
  await new Promise((resolve) => setTimeout(resolve, 20))
  assert.notEqual(app.updateState()?.state, 'available')
  ok('update U1 App: late response after unmount is not applied')
}

async function testAppUnmountDuringLocalReadStartsNoDiscovery() {
  const gate = deferred()
  let stateCalls = 0
  let checkCalls = 0
  let downloadCalls = 0
  let installCalls = 0
  const api = {
    get_bootstrap: async () => ({ bridge_protocol: 1, launch_token: 'T' }),
    page_ready: async () => ({ accepted: true }),
    get_app_identity: async () => status().current,
    check_for_update: async () => {
      checkCalls += 1
      return status({ state: 'available', target })
    },
    get_update_state: () => {
      stateCalls += 1
      return gate.promise
    },
    start_update_download: async () => {
      downloadCalls += 1
      return status({ state: 'downloading', target })
    },
    install_update: async () => {
      installCalls += 1
      return { accepted: false }
    },
  }
  const { harness } = await mountApp({ api })
  const app = harness.window.__d1App
  await waitUntil(() => stateCalls === 1, 'initial local read')
  harness.unmount()
  gate.resolve(
    status({
      state: 'idle',
      last_install_failure: lastInstallFailure({ plan_id: 'plan-unmounted' }),
    }),
  )
  await new Promise((resolve) => setTimeout(resolve, 20))
  assert.equal(checkCalls, 0)
  assert.equal(downloadCalls, 0)
  assert.equal(installCalls, 0)
  assert.equal(app.updateOpen(), false)
  assert.equal(app.updatePollActive(), false)
  ok('update: unmount during the startup local read starts no stale discovery or actions')
}

async function testAppManualActionSupersedesStartupDiscovery() {
  const localGate = deferred()
  let stateCalls = 0
  let checkCalls = 0
  const api = {
    get_bootstrap: async () => ({ bridge_protocol: 1, launch_token: 'T' }),
    page_ready: async () => ({ accepted: true }),
    get_app_identity: async () => status().current,
    check_for_update: async () => {
      checkCalls += 1
      return status({ state: 'available', target })
    },
    get_update_state: () => {
      stateCalls += 1
      return localGate.promise
    },
  }
  const { harness } = await mountApp({ api })
  const app = harness.window.__d1App
  try {
    await waitUntil(() => stateCalls === 1, 'pending startup local read')
    await app.checkUpdate()
    assert.equal(checkCalls, 1)
    localGate.resolve(
      status({
        state: 'idle',
        last_install_failure: lastInstallFailure({ plan_id: 'plan-superseded' }),
      }),
    )
    await new Promise((resolve) => setTimeout(resolve, 20))
    assert.equal(checkCalls, 1, 'superseded startup read must not launch another check')
    assert.equal(app.updateOpen(), true)
    ok('update: a newer manual action supersedes the pending startup discovery')
  } finally {
    harness.unmount()
  }
}

async function testAppEchoesUpdatePlanInPageReady() {
  let readyPayload = null
  const plan = {
    plan_id: 'plan-ready',
    nonce: 'nonce-ready',
    version: '0.2.0',
    build_id: 'build-ready',
  }
  const api = {
    get_bootstrap: async () => ({
      bridge_protocol: 1,
      launch_token: 'T',
      update_install: plan,
    }),
    page_ready: async (payload) => {
      readyPayload = payload
      return { accepted: true }
    },
    check_for_update: async () => status({ state: 'unconfigured' }),
    get_update_state: async () => status({ state: 'unconfigured' }),
  }
  const { harness } = await mountApp({ api })
  try {
    await waitUntil(() => readyPayload !== null, 'page ready')
    assert.deepEqual(readyPayload.update_install, plan)
    ok('update U2 App: page_ready echoes only the host-provided plan identity')
  } finally {
    harness.unmount()
  }
}

async function testAppInstallIntentOnlyAfterHostAccepts() {
  let calls = 0
  const api = {
    get_bootstrap: async () => ({ bridge_protocol: 1, launch_token: 'T' }),
    page_ready: async () => ({ accepted: true }),
    check_for_update: async () => status({ state: 'ready', target, install_available: true }),
    get_update_state: async () => status({ state: 'ready', target, install_available: true }),
    install_update: async () => {
      calls += 1
      return { accepted: true, state: 'pending', plan_id: 'plan-1' }
    },
  }
  const { harness } = await mountApp({ api })
  try {
    await waitUntil(() => harness.window.__d1App.updateState()?.state === 'ready', 'ready state')
    harness.window.__d1App.openUpdate()
    await settle()
    await harness.window.__d1App.installUpdate()
    assert.equal(calls, 1)
    assert.equal(harness.window.__d1App.installRequested(), true)
    ok('update U2 App: explicit install calls the host once and records the intent')
  } finally {
    harness.unmount()
  }
}

async function testAppInstallRejectedClearsIntent() {
  const api = {
    get_bootstrap: async () => ({ bridge_protocol: 1, launch_token: 'T' }),
    page_ready: async () => ({ accepted: true }),
    check_for_update: async () => status({ state: 'ready', target, install_available: true }),
    get_update_state: async () => status({ state: 'ready', target, install_available: true }),
    install_update: async () => ({ accepted: false, reason: 'UPDATE_INSTALL_UNAVAILABLE' }),
  }
  const { harness } = await mountApp({ api })
  try {
    await waitUntil(() => harness.window.__d1App.updateState()?.state === 'ready', 'ready state')
    harness.window.__d1App.openUpdate()
    await settle()
    await harness.window.__d1App.installUpdate()
    assert.equal(harness.window.__d1App.installRequested(), false)
    assert.equal(harness.window.__d1App.installError(), 'UPDATE_INSTALL_UNAVAILABLE')
    ok('update U2 App: a refused install clears the intent and keeps the app editable')
  } finally {
    harness.unmount()
  }
}

async function testAppCanceledCloseRevokesInstallIntent() {
  const api = {
    get_bootstrap: async () => ({ bridge_protocol: 1, launch_token: 'T' }),
    page_ready: async () => ({ accepted: true }),
    check_for_update: async () => status({ state: 'ready', target, install_available: true }),
    get_update_state: async () => status({ state: 'ready', target, install_available: true }),
    install_update: async () => ({ accepted: true, state: 'pending', plan_id: 'plan-c' }),
    get_close_state: async () => ({ state: 'pending', generation: 1 }),
    complete_close: async () => ({ accepted: true, state: 'canceled' }),
  }
  const { harness } = await mountApp({ api })
  try {
    await waitUntil(() => harness.window.__d1App.updateState()?.state === 'ready', 'ready state')
    harness.window.__d1App.openUpdate()
    await settle()
    await harness.window.__d1App.installUpdate()
    assert.equal(harness.window.__d1App.installRequested(), true)
    await harness.window.__kgmHandlers.onRequestClose('c1', 1)
    await waitUntil(
      () => harness.window.__d1App.installRequested() === false,
      'install intent cleared after the canceled close',
    )
    assert.equal(harness.window.__d1App.installRequested(), false)
    assert.match(harness.window.__d1App.installError(), /关闭未完成/)
    ok('update U2 App: a canceled close clears the install intent before any later close')
  } finally {
    harness.unmount()
  }
}

async function testAppLateRefreshResponseIgnored() {
  const first = deferred()
  let stateCalls = 0
  const api = {
    get_bootstrap: async () => ({ bridge_protocol: 1, launch_token: 'T' }),
    page_ready: async () => ({ accepted: true }),
    get_app_identity: async () => status().current,
    check_for_update: async () => status({ state: 'available', target }),
    get_update_state: () => {
      stateCalls += 1
      if (stateCalls === 1) return Promise.resolve(status({ state: 'idle' }))
      if (stateCalls === 2) return first.promise
      return Promise.resolve(status({ state: 'up_to_date' }))
    },
  }
  const { harness } = await mountApp({ api })
  const app = harness.window.__d1App
  try {
    await waitUntil(() => app.updateState()?.state === 'available', 'available')
    const older = app.refreshUpdate()
    await app.refreshUpdate()
    assert.equal(app.updateState().state, 'up_to_date')
    first.resolve(status({ state: 'available', target }))
    await older
    await new Promise((resolve) => setTimeout(resolve, 20))
    assert.equal(app.updateState().state, 'up_to_date')
    ok('update U1 App: an older refresh response cannot overwrite a newer result')
  } finally {
    harness.unmount()
  }
}

async function testReadyInstallConfirmation() {
  const withoutInstall = await mountPanel({
    status: status({ state: 'ready', target, progress: { downloaded: 2048, total: 2048, percent: 100 } }),
  })
  assert.ok(byD1(withoutInstall.mountEl, 'update-ready'))
  assert.equal(byButton(withoutInstall.mountEl, 'update-install'), null)
  const text = nodeText(withoutInstall.mountEl)
  assert.match(text, /当前程序和数据尚未改动/)
  assert.match(text, /仅下载不会安装/)
  ok('update U1: ready without host authorization still has no install action')

  const blocked = await mountPanel({
    status: status({
      state: 'ready',
      target,
      install_available: false,
      install_state: 'needs_review',
      install_reason: 'INSTALL_RESULT_UNKNOWN',
      progress: { downloaded: 2048, total: 2048, percent: 100 },
    }),
  })
  assert.ok(byD1(blocked.mountEl, 'update-install-blocked'))
  const blockedText = nodeText(blocked.mountEl)
  assert.match(blockedText, /安装结果尚未确认/)
  assert.match(blockedText, /已安装版本/)
  assert.match(blockedText, /重新打开应用/)
  assert.match(blockedText, /完整安装程序覆盖安装/)
  assert.match(blockedText, /不要删除或改名安装目录/)
  assert.match(blockedText, /保留安装目录、更新记录和备份/)
  assert.equal(byButton(blocked.mountEl, 'update-install'), null)
  ok('update U2: an unknown install result has a safe check/recovery path and no install action')

  const staleUnknown = await mountPanel({
    status: status({
      state: 'ready',
      target,
      install_available: true,
      install_state: 'unknown',
      install_reason: 'INSTALL_RESULT_UNKNOWN',
      progress: { downloaded: 2048, total: 2048, percent: 100 },
    }),
  })
  assert.ok(byD1(staleUnknown.mountEl, 'update-install-blocked'))
  assert.match(nodeText(staleUnknown.mountEl), /安装结果尚未确认/)
  assert.equal(byButton(staleUnknown.mountEl, 'update-install'), null)
  ok('update U2: a stale install_available flag cannot reopen an unsafe install')

  const ready = status({
    state: 'ready',
    target,
    install_available: true,
    progress: { downloaded: 2048, total: 2048, percent: 100 },
  })
  const withInstall = await mountPanel({ status: ready })
  const install = byButton(withInstall.mountEl, 'update-install')
  assert.ok(install)
  install.props.onClick({})
  await settle()
  assert.ok(byD1(withInstall.mountEl, 'update-install-confirm'))
  const confirm = byButton(withInstall.mountEl, 'update-install-confirm-button')
  assert.ok(confirm)
  confirm.props.onClick({})
  assert.deepEqual(withInstall.emitted.at(-1), ['install'])
  ok('update U2: ready requires an explicit confirmation before emitting install')
}

async function testAvailableShowsTargetAndDownload() {
  const { mountEl, emitted } = await mountPanel({ status: status({ state: 'available', target }) })
  assert.match(nodeText(byD1(mountEl, 'update-target')), /v0\.2\.0/)
  assert.match(nodeText(byD1(mountEl, 'update-release-notes')), /第一行\n第二行/)
  const download = byButton(mountEl, 'update-download')
  assert.ok(download)
  download.props.onClick({})
  assert.deepEqual(emitted.at(-1), ['download'])
  assert.equal(byButton(mountEl, 'update-install'), null)
  ok('update U1: available target, release notes and download are shown')
}

async function testDownloadingProgressAndCancel() {
  const { mountEl, emitted } = await mountPanel({
    status: status({
      state: 'downloading',
      target,
      progress: { downloaded: 1024, total: 2048, percent: 50 },
    }),
  })
  assert.match(nodeText(mountEl), /50%/)
  const cancel = byButton(mountEl, 'update-cancel')
  assert.ok(cancel)
  cancel.props.onClick({})
  assert.deepEqual(emitted.at(-1), ['cancel'])
  ok('update U1: downloading shows bounded progress and explicit cancel')
}

async function testPanelShowsLastInstallFailureIndependentOfState() {
  for (const state of ['idle', 'checking', 'available', 'up_to_date']) {
    const panel = await mountPanel({
      status: status({
        state,
        target: state === 'available' ? target : null,
        last_install_failure: lastInstallFailure(),
      }),
    })
    const alert = byD1(panel.mountEl, 'update-last-install-failure')
    assert.ok(alert, `${state} must show the last install failure`)
    const text = nodeText(alert)
    assert.match(text, /上次更新未完成/)
    assert.match(text, /v0\.2\.0/)
    assert.match(text, /v0\.1\.0/)
    assert.match(text, /路径过长/)
    assert.match(text, /等待修复版/)
    assert.match(text, /不需要修改注册表/)
    assert.match(text, /INSTALL_PACKAGE_PATH_TOO_LONG/)
  }

  const hidden = await mountPanel({
    status: status({
      state: 'up_to_date',
      current: { ...status().current, version: '0.2.0' },
      last_install_failure: lastInstallFailure(),
    }),
  })
  assert.equal(byD1(hidden.mountEl, 'update-last-install-failure'), null)

  const legacy = await mountPanel({
    status: status({
      state: 'idle',
      last_install_failure: lastInstallFailure({ code: 'INSTALL_PACKAGE_INVALID' }),
    }),
  })
  assert.match(nodeText(byD1(legacy.mountEl, 'update-last-install-failure')), /校验不通过/)

  const io = await mountPanel({
    status: status({
      state: 'idle',
      last_install_failure: lastInstallFailure({ code: 'INSTALL_PACKAGE_IO_ERROR' }),
    }),
  })
  assert.match(nodeText(byD1(io.mountEl, 'update-last-install-failure')), /读取或解压失败/)

  const unknown = await mountPanel({
    status: status({
      state: 'idle',
      last_install_failure: lastInstallFailure({ code: 'INSTALL_PACKAGE_OTHER' }),
    }),
  })
  const unknownText = nodeText(byD1(unknown.mountEl, 'update-last-install-failure'))
  assert.match(unknownText, /上次安装未完成/)
  assert.match(unknownText, /不要盲目重复安装/)
  assert.doesNotMatch(unknownText, /已保留旧版/)
  assert.doesNotMatch(unknownText, /路径过长/)

  const cancelled = await mountPanel({
    status: status({ state: 'cancelled', last_install_failure: null }),
  })
  assert.equal(byD1(cancelled.mountEl, 'update-last-install-failure'), null)
  assert.ok(byD1(cancelled.mountEl, 'update-cancelled'))

  const available = await mountPanel({
    status: status({
      state: 'available',
      target,
      download_available: true,
      last_install_failure: lastInstallFailure(),
    }),
  })
  assert.ok(byButton(available.mountEl, 'update-download'))
  assert.ok(byButton(available.mountEl, 'update-check'))
  const ready = await mountPanel({
    status: status({
      state: 'ready',
      target,
      install_available: true,
      last_install_failure: lastInstallFailure(),
    }),
  })
  assert.ok(byButton(ready.mountEl, 'update-install'))
  ok('update: last-install failure is independent of state, mapped and does not block a legal update')
}

async function testFailedAndUnconfiguredStates() {
  const failed = await mountPanel({
    status: status({
      state: 'failed',
      target,
      error_code: 'UPDATE_PACKAGE_INVALID',
      error_message: '下载包结构或清单不合法',
    }),
  })
  assert.ok(byD1(failed.mountEl, 'update-error'))
  assert.ok(byButton(failed.mountEl, 'update-retry'))
  failed.mountEl && byButton(failed.mountEl, 'update-retry').props.onClick({})
  assert.deepEqual(failed.emitted.at(-1), ['retry'])

  const unconfigured = await mountPanel({
    status: status({ state: 'unconfigured', reason: 'UPDATE_CHANNEL_UNCONFIGURED' }),
  })
  assert.ok(byD1(unconfigured.mountEl, 'update-unconfigured'))
  assert.equal(byButton(unconfigured.mountEl, 'update-download'), null)
  assert.match(nodeText(unconfigured.mountEl), /不会联网猜测地址/)
  ok('update U1: failed and unconfigured states are explicit; no install appears')
}


async function testNoReleaseAndUnavailableDownload() {
  const noRelease = await mountPanel({ status: status({ state: 'no_release' }) })
  assert.ok(byD1(noRelease.mountEl, 'update-no-release'))
  assert.equal(byButton(noRelease.mountEl, 'update-download'), null)

  const unavailable = await mountPanel({
    status: status({
      state: 'available',
      target,
      download_available: false,
      allow_install: false,
      error_code: 'UPDATE_ASSETS_MISSING',
      reason: 'UPDATE_ASSETS_MISSING',
    }),
  })
  assert.ok(byD1(unavailable.mountEl, 'update-unavailable'))
  assert.equal(byButton(unavailable.mountEl, 'update-download'), null)
  assert.match(nodeText(unavailable.mountEl), /缺少固定更新清单|源码运行/)

  const helperMissing = await mountPanel({
    status: status({
      state: 'available',
      target,
      download_available: false,
      allow_install: false,
      install_block_reason: 'UPDATE_INSTALL_HELPER_MISSING',
    }),
  })
  assert.ok(byD1(helperMissing.mountEl, 'update-unavailable'))
  assert.equal(byButton(helperMissing.mountEl, 'update-download'), null)
  assert.match(nodeText(helperMissing.mountEl), /未包含独立更新器/)
  assert.match(nodeText(helperMissing.mountEl), /手工安装/)
  ok('update GitHub: no formal Release and discovered-but-unavailable are distinct')
}

async function testPanelShowsInstalledAndCheckChannelsSeparately() {
  const preview = status({
    current: {
      ...status().current,
      channel: 'preview',
      version: '0.1.0-listening-test.20261107',
    },
    installed_channel: 'preview',
    check_channel: 'stable',
    available_channels: ['stable', 'preview'],
    channel_switch_available: true,
  })
  const { mountEl, emitted } = await mountPanel({ status: preview })
  const text = nodeText(mountEl)
  assert.match(text, /已安装版本：v0\.1\.0-listening-test\.20261107/)
  assert.match(text, /当前渠道：预览版/)
  assert.match(text, /检查渠道/)
  const group = byD1(mountEl, 'update-channel-group')
  assert.ok(group)
  assert.equal(group.props['data-disabled'], 'false')
  group.props.onChange('preview')
  assert.deepEqual(emitted.at(-1), ['switch-channel', 'preview'])
  ok('update #4: installed version/channel and check preference are separate and switch explicitly')
}

async function testPanelChannelSwitchDisabledWhileBusyOrHandoff() {
  for (const value of [
    status({ state: 'checking', channel_switch_available: false }),
    status({ state: 'ready', install_state: 'pending', install_available: true }),
  ]) {
    const { mountEl, emitted } = await mountPanel({ status: value })
    const group = byD1(mountEl, 'update-channel-group')
    assert.equal(group.props['data-disabled'], 'true')
    group.props.onChange('preview')
    assert.equal(emitted.filter((item) => item[0] === 'switch-channel').length, 0)
  }
  ok('update #4: channel switching is blocked during checking or install handoff')
}

async function testPanelPreviewAndIncompleteStates() {
  const previewTarget = {
    ...target,
    channel: 'preview',
    version: '0.2.0-listening-test.3',
  }
  const preview = await mountPanel({
    status: status({
      state: 'available',
      target: previewTarget,
      check_channel: 'preview',
      installed_channel: 'preview',
      error_code: 'UPDATE_PREVIEW_TRUST_PENDING',
      reason: 'UPDATE_PREVIEW_TRUST_PENDING',
      download_available: false,
    }),
  })
  assert.match(nodeText(byD1(preview.mountEl, 'update-target')), /预览版/)
  assert.ok(byD1(preview.mountEl, 'update-unavailable'))
  assert.equal(byButton(preview.mountEl, 'update-download'), null)
  assert.match(nodeText(preview.mountEl), /签名清单和关闭交接审核后开放/)

  const incomplete = await mountPanel({
    status: status({
      state: 'incomplete',
      check_channel: 'preview',
      reason: 'UPDATE_CHECK_INCOMPLETE',
      channel_switch_available: true,
    }),
  })
  assert.ok(byD1(incomplete.mountEl, 'update-incomplete'))
  assert.ok(byButton(incomplete.mountEl, 'update-retry'))
  ok('update #4: preview target is discoverable without download; incomplete pagination is explicit')
}

async function testPanelLocksAllEntriesWhileSwitchCommits() {
  const { mountEl, emitted } = await mountPanel({
    status: status({ state: 'available', target }),
    operationBusy: true,
    switching: true,
  })
  assert.ok(byD1(mountEl, 'update-switching'))
  assert.equal(await evaluateDisabled(mountEl, 'update-check'), true)
  assert.equal(byButton(mountEl, 'update-download'), null)
  assert.equal(byButton(mountEl, 'update-install'), null)
  const group = byD1(mountEl, 'update-channel-group')
  assert.equal(group.props['data-disabled'], 'true')
  group.props.onChange('preview')
  assert.equal(emitted.filter((item) => item[0] === 'switch-channel').length, 0)
  ok('update #4: a channel switch commit locks check, download, install and a second switch')
}

function evaluateDisabled(root, value) {
  const node = byButton(root, value)
  return node?.props?.disabled === true
}

async function testPanelStableBelowInstalledNotice() {
  const { mountEl } = await mountPanel({
    status: status({
      state: 'up_to_date',
      reason: 'UPDATE_STABLE_BELOW_INSTALLED',
      check_channel: 'stable',
      installed_channel: 'preview',
      current: {
        ...status().current,
        channel: 'preview',
        version: '0.2.0-listening-test.5',
      },
    }),
  })
  const notice = byD1(mountEl, 'update-channel-notice')
  assert.ok(notice)
  assert.match(nodeText(notice), /等待匹配或更高的正式版/)
  ok('update #4: a lower stable release is explained without pretending the channel is current')
}

async function testAppChannelSwitchDropsTargetAndIgnoresOldRefresh() {
  const gate = deferred()
  let stateCalls = 0
  let switchCalls = 0
  const api = {
    get_bootstrap: async () => ({ bridge_protocol: 1, launch_token: 'T' }),
    page_ready: async () => ({ accepted: true }),
    get_app_identity: async () => status().current,
    check_for_update: async () => status({ state: 'available', target }),
    get_update_state: async () => {
      stateCalls += 1
      if (stateCalls === 1) return status({ state: 'idle' })
      if (stateCalls === 2) return gate.promise
      return status({ state: 'idle', target: null, check_channel: 'preview' })
    },
    set_update_channel: async (channel) => {
      switchCalls += 1
      assert.equal(channel, 'preview')
      return status({ state: 'idle', target: null, check_channel: 'preview' })
    },
  }
  const { harness } = await mountApp({ api })
  const app = harness.window.__d1App
  try {
    await waitUntil(() => app.updateState()?.state === 'available', 'available')
    const older = app.refreshUpdate()
    await app.switchUpdateChannel('preview')
    assert.equal(switchCalls, 1)
    assert.equal(app.updateState().state, 'idle')
    assert.equal(app.updateState().target, null)
    assert.equal(app.updateState().check_channel, 'preview')
    gate.resolve(status({ state: 'available', target }))
    await older
    await new Promise((resolve) => setTimeout(resolve, 20))
    assert.equal(app.updateState().state, 'idle')
    assert.equal(app.updateState().target, null)
    ok('update #4: channel switch clears the old target and a late refresh cannot restore it')
  } finally {
    harness.unmount()
  }
}

async function testAppSwitchCommitLocksCheckDownloadAndInstall() {
  const switchGate = deferred()
  let checkCalls = 0
  let switchCalls = 0
  let downloadCalls = 0
  let installCalls = 0
  const api = {
    get_bootstrap: async () => ({ bridge_protocol: 1, launch_token: 'T' }),
    page_ready: async () => ({ accepted: true }),
    get_app_identity: async () => status().current,
    check_for_update: async () => {
      checkCalls += 1
      return status({ state: 'available', target })
    },
    set_update_channel: async (channel) => {
      switchCalls += 1
      await switchGate.promise
      return status({ state: 'idle', target: null, check_channel: channel })
    },
    get_update_state: async () => status({ state: 'idle', target: null, check_channel: 'preview' }),
    start_update_download: async () => {
      downloadCalls += 1
      return status({ state: 'downloading', target })
    },
    install_update: async () => {
      installCalls += 1
      return { accepted: false, reason: 'UPDATE_INSTALL_UNAVAILABLE' }
    },
  }
  const { harness } = await mountApp({ api })
  const app = harness.window.__d1App
  try {
    await waitUntil(() => app.updateState()?.state === 'available', 'available')
    const switching = app.switchUpdateChannel('preview')
    await settle()
    assert.equal(app.updateSwitching(), true)
    await app.checkUpdate()
    await app.downloadUpdate()
    await app.installUpdate()
    await app.switchUpdateChannel('stable')
    assert.equal(checkCalls, 1)
    assert.equal(downloadCalls, 0)
    assert.equal(installCalls, 0)
    assert.equal(switchCalls, 1)
    switchGate.resolve()
    await switching
    assert.equal(app.updateSwitching(), false)
    assert.equal(app.updateState().state, 'idle')
    assert.equal(app.updateState().target, null)
    assert.equal(app.updateState().check_channel, 'preview')
    ok('update #4: switch commit synchronously locks check/download/install/second switch')
  } finally {
    harness.unmount()
  }
}

async function testAppSwitchBridgeFailureReconcilesActualHostChannel() {
  const api = {
    get_bootstrap: async () => ({ bridge_protocol: 1, launch_token: 'T' }),
    page_ready: async () => ({ accepted: true }),
    get_app_identity: async () => status().current,
    check_for_update: async () => status({ state: 'available', target }),
    set_update_channel: async () => {
      throw new Error('synthetic lost switch reply')
    },
    get_update_state: async () =>
      status({ state: 'idle', target: null, check_channel: 'preview' }),
  }
  const { harness } = await mountApp({ api })
  const app = harness.window.__d1App
  try {
    await waitUntil(() => app.updateState()?.state === 'available', 'available')
    await app.switchUpdateChannel('preview')
    assert.equal(app.updateSwitching(), false)
    assert.equal(app.updateState().state, 'idle')
    assert.equal(app.updateState().target, null)
    assert.equal(app.updateState().check_channel, 'preview')
    assert.equal(app.updateState().channel_switch_error, null)
    ok('update #4: a lost switch reply re-reads and applies the actual host channel')
  } finally {
    harness.unmount()
  }
}

async function testPanelSwitchUnknownHidesOldTargetAndOffersRecovery() {
  const { mountEl, emitted } = await mountPanel({
    status: status({
      state: 'switch_unknown',
      reason: 'UPDATE_CHANNEL_SWITCH_UNKNOWN',
      target: null,
      download_available: false,
      channel_switch_available: false,
      channel_switch_error: 'UPDATE_CHANNEL_SWITCH_UNKNOWN',
    }),
  })
  assert.ok(byD1(mountEl, 'update-switch-unknown'))
  assert.equal(byButton(mountEl, 'update-download'), null)
  assert.equal(byButton(mountEl, 'update-install'), null)
  assert.equal(byD1(mountEl, 'update-target'), null)
  const group = byD1(mountEl, 'update-channel-group')
  assert.equal(group.props['data-disabled'], 'true')
  const refresh = byButton(mountEl, 'update-refresh')
  const recheck = byButton(mountEl, 'update-recheck')
  assert.ok(refresh)
  assert.ok(recheck)
  refresh.props.onClick({})
  assert.deepEqual(emitted.at(-1), ['refresh'])
  recheck.props.onClick({})
  assert.deepEqual(emitted.at(-1), ['check'])
  ok('update #4: unknown host channel hides the old target and offers refresh/recheck')
}

async function testAppSwitchAndReadLossClearsTargetUntilRecovery() {
  let stateCalls = 0
  let checkPreview = false
  const previewTarget = {
    ...target,
    channel: 'preview',
    version: '0.2.0-listening-test.10',
  }
  const api = {
    get_bootstrap: async () => ({ bridge_protocol: 1, launch_token: 'T' }),
    page_ready: async () => ({ accepted: true }),
    get_app_identity: async () => status().current,
    check_for_update: async () =>
      checkPreview
        ? status({
            state: 'available',
            target: previewTarget,
            check_channel: 'preview',
            download_available: false,
            reason: 'UPDATE_PREVIEW_TRUST_PENDING',
            error_code: 'UPDATE_PREVIEW_TRUST_PENDING',
          })
        : status({ state: 'available', target }),
    set_update_channel: async () => {
      throw new Error('synthetic lost switch reply')
    },
    get_update_state: async () => {
      stateCalls += 1
      if (stateCalls === 1) {
        return status({ state: 'idle', target: null })
      }
      if (stateCalls <= 3) throw new Error('synthetic lost state reply')
      return status({
        state: 'idle',
        target: null,
        check_channel: 'preview',
        channel_switch_available: true,
      })
    },
  }
  const { harness } = await mountApp({ api })
  const app = harness.window.__d1App
  try {
    await waitUntil(() => app.updateState()?.state === 'available', 'available')
    await app.switchUpdateChannel('preview')
    const unknown = app.updateState()
    assert.equal(unknown.state, 'switch_unknown')
    assert.equal(unknown.target, null)
    assert.equal(unknown.download_available, false)
    assert.equal(unknown.channel_switch_available, false)
    assert.equal(unknown.channel_switch_error, 'UPDATE_CHANNEL_SWITCH_UNKNOWN')
    assert.equal(app.updateSwitching(), false)

    await app.refreshUpdate()
    assert.equal(app.updateState().state, 'switch_unknown')
    assert.equal(app.updateState().target, null)

    await app.refreshUpdate()
    assert.equal(app.updateState().state, 'idle')
    assert.equal(app.updateState().target, null)
    assert.equal(app.updateState().check_channel, 'preview')
    assert.equal(app.updateState().channel_switch_available, true)
    assert.equal(app.updateState().channel_switch_error, null)

    checkPreview = true
    await app.checkUpdate()
    assert.equal(app.updateState().state, 'available')
    assert.equal(app.updateState().target.version, '0.2.0-listening-test.10')
    assert.equal(app.updateState().target.channel, 'preview')
    assert.equal(app.updateState().download_available, false)
    ok('update #4: lost switch and read replies clear the target, then recover on preview only')
  } finally {
    harness.unmount()
  }
}

async function testAppSwitchFailureReadsExactOldStateNormally() {
  const api = {
    get_bootstrap: async () => ({ bridge_protocol: 1, launch_token: 'T' }),
    page_ready: async () => ({ accepted: true }),
    get_app_identity: async () => status().current,
    check_for_update: async () => status({ state: 'available', target }),
    set_update_channel: async () => {
      throw new Error('synthetic lost switch reply')
    },
    get_update_state: async () =>
      status({ state: 'available', target, check_channel: 'stable' }),
  }
  const { harness } = await mountApp({ api })
  const app = harness.window.__d1App
  try {
    await waitUntil(() => app.updateState()?.state === 'available', 'available')
    await app.switchUpdateChannel('preview')
    assert.equal(app.updateState().state, 'available')
    assert.equal(app.updateState().target.version, '0.2.0')
    assert.equal(app.updateState().check_channel, 'stable')
    assert.equal(app.updateState().channel_switch_available, true)
    assert.equal(app.updateState().channel_switch_error, 'UPDATE_CHANNEL_SWITCH_FAILED')
    ok('update #4: an exact old host state is shown normally after a lost switch reply')
  } finally {
    harness.unmount()
  }
}

async function testPanelBlocksOnlyProvenIncompatibleHelper() {
  const previewTarget = {
    ...target,
    channel: 'preview',
    version: '1.0.3-test.20261208v1',
  }
  const blocked = await mountPanel({
    status: status({
      state: 'available',
      target: previewTarget,
      download_available: true,
      target_helper_grammar: 'date_indexed',
      helper_version: '1.0.1',
      helper_preview_capabilities: ['listening'],
    }),
  })
  const alert = byD1(blocked.mountEl, 'update-helper-upgrade')
  assert.ok(alert, 'old helper alert shown')
  assert.match(nodeText(alert), /1\.0\.1/)
  assert.match(nodeText(alert), /1\.0\.3-test\.20261208v1/)
  assert.match(nodeText(alert), /KGNext-Windows-x64-Preview-Setup\.exe/)
  assert.equal(byButton(blocked.mountEl, 'update-download'), null)

  const supported = await mountPanel({
    status: status({
      state: 'available',
      target: previewTarget,
      download_available: true,
      target_helper_grammar: 'date_indexed',
      helper_version: '1.0.2',
      helper_preview_capabilities: ['listening', 'test', 'date', 'date_indexed'],
    }),
  })
  assert.equal(byD1(supported.mountEl, 'update-helper-upgrade'), null)
  assert.ok(byButton(supported.mountEl, 'update-download'))

  const unknown = await mountPanel({
    status: status({
      state: 'available',
      target: previewTarget,
      download_available: true,
      target_helper_grammar: 'date_indexed',
      helper_version: null,
      helper_preview_capabilities: null,
    }),
  })
  assert.equal(byD1(unknown.mountEl, 'update-helper-upgrade'), null)
  assert.ok(byButton(unknown.mountEl, 'update-download'))
  ok('update: only a proven incompatible helper blocks the target; unknown is not refused')
}
async function testPanelExplainsMetadataInstallFailure() {
  const { mountEl } = await mountPanel({
    status: status({
      last_install_failure: lastInstallFailure({ code: 'UPDATE_METADATA_INVALID' }),
    }),
  })
  const reason = byD1(mountEl, 'update-last-install-failure-reason')
  assert.ok(reason)
  const reasonText = nodeText(reason)
  assert.match(reasonText, /当前程序、档案和原有数据未被替换/)
  assert.match(reasonText, /无需卸载应用或删除档案/)
  assert.match(reasonText, /建议先做一次完整备份/)
  assert.match(reasonText, /当前渠道的完整安装程序覆盖升级更新器/)
  assert.match(reasonText, /再重新检查预览/)
  assert.match(reasonText, /预览安装视为独立档案/)
  assert.match(reasonText, /KGNext-Windows-x64-Setup\.exe/)
  assert.match(reasonText, /KGNext-Windows-x64-Preview-Setup\.exe/)
  assert.doesNotMatch(reasonText, /当前安装的独立更新器（v/, 'metadata failure alone has no helper-version evidence')
  ok('update: metadata install failure gives actionable backup/overwrite guidance without guessing the helper version')
}

async function testPanelShowsHelperVersionOnlyForKnownIncompatibleTarget() {
  const previewTarget = { ...target, channel: 'preview', version: '1.0.3-test.20261211v1' }
  const known = await mountPanel({
    status: status({
      state: 'failed',
      target: previewTarget,
      helper_version: '1.0.1',
      target_helper_grammar: 'date_indexed',
      helper_preview_capabilities: ['listening'],
      last_install_failure: lastInstallFailure({ code: 'UPDATE_METADATA_INVALID' }),
    }),
  })
  const knownReason = nodeText(byD1(known.mountEl, 'update-last-install-failure-reason'))
  assert.match(knownReason, /当前安装的独立更新器（v1\.0\.1）/)
  assert.match(knownReason, /已被确认不认识该目标版本编号/)

  const generic = await mountPanel({
    status: status({
      state: 'failed',
      target: previewTarget,
      helper_version: '1.0.2',
      target_helper_grammar: 'date_indexed',
      helper_preview_capabilities: ['listening', 'test', 'date', 'date_indexed'],
      last_install_failure: lastInstallFailure({ code: 'UPDATE_METADATA_INVALID' }),
    }),
  })
  const genericReason = nodeText(byD1(generic.mountEl, 'update-last-install-failure-reason'))
  assert.doesNotMatch(genericReason, /当前安装的独立更新器（v1\.0\.2）/)
  ok('update: helper version appears only when the target is proven incompatible, not for every metadata error')
}

async function testProgressAndCloseStayVisibleWhileDownloading() {
  const downloading = await mountPanel({
    status: status({
      state: 'downloading',
      target,
      progress: { downloaded: 1024, total: 2048, percent: 50 },
    }),
  })
  assert.ok(byD1(downloading.mountEl, 'update-progress-sheet'))
  assert.match(nodeText(byD1(downloading.mountEl, 'update-phase')), /正在下载完整包/)
  assert.match(nodeText(downloading.mountEl), /已下载 1\.0 KB \/ 2\.0 KB（50%）/)
  assert.ok(byButton(downloading.mountEl, 'update-cancel'))
  byButton(downloading.mountEl, 'update-close').props.onClick({})
  await settle()
  assert.equal(
    downloading.emitted.some((item) => item[0] === 'update:open'),
    false,
    'the downloading panel is kept in the foreground',
  )
  assert.match(nodeText(downloading.mountEl), /下载进行中/)
  ok('update: downloading keeps the foreground panel open with bytes, progress and cancel')
}

async function testVerifyingAndReadyShowClearBytesAndInstallState() {
  const verifying = await mountPanel({
    status: status({
      state: 'verifying',
      target,
      progress: { downloaded: 2048, total: 2048, percent: 100 },
    }),
  })
  assert.match(nodeText(byD1(verifying.mountEl, 'update-phase')), /正在校验完整包/)
  assert.match(nodeText(verifying.mountEl), /下载已完成 2\.0 KB，正在校验完整包/)
  assert.equal(byButton(verifying.mountEl, 'update-cancel'), null)

  const ready = await mountPanel({
    status: status({
      state: 'ready',
      target,
      install_available: true,
      progress: { downloaded: 2048, total: 2048, percent: 100 },
    }),
  })
  assert.match(nodeText(byD1(ready.mountEl, 'update-phase')), /下载并校验，尚未发起安装/)
  assert.match(nodeText(ready.mountEl), /已下载并校验 2\.0 KB（100%）/)
  assert.match(nodeText(byD1(ready.mountEl, 'update-status-install')), /已下载，尚未安装/)
  assert.ok(byD1(ready.mountEl, 'update-downloaded-note'))
  ok('update: verifying and ready show distinct bytes, phase and downloaded-vs-installed state')
}

async function testInstallRequestedIsDistinctAndNotRepeatable() {
  const requested = await mountPanel({
    status: status({
      state: 'ready',
      target,
      install_available: false,
      install_state: 'authorized',
      progress: { downloaded: 2048, total: 2048, percent: 100 },
    }),
  })
  assert.ok(byD1(requested.mountEl, 'update-install-requested'))
  assert.match(nodeText(requested.mountEl), /安装已请求/)
  assert.match(nodeText(requested.mountEl), /请勿重复点击/)
  assert.equal(byButton(requested.mountEl, 'update-install'), null)
  assert.match(nodeText(byD1(requested.mountEl, 'update-status-install')), /安装已请求/)

  const unknown = await mountPanel({
    status: status({
      state: 'ready',
      target,
      install_available: false,
      install_state: 'unknown',
      install_reason: 'INSTALL_READY_TIMEOUT',
      install_result: { status: 'unknown', code: 'INSTALL_READY_TIMEOUT' },
      progress: { downloaded: 2048, total: 2048, percent: 100 },
    }),
  })
  assert.ok(byD1(unknown.mountEl, 'update-install-blocked'))
  assert.match(nodeText(unknown.mountEl), /安装结果尚未确认/)
  assert.match(
    nodeText(byD1(unknown.mountEl, 'update-install-result-code')),
    /INSTALL_READY_TIMEOUT/,
  )
  assert.equal(byButton(unknown.mountEl, 'update-install'), null)

  const failed = await mountPanel({
    status: status({
      state: 'ready',
      target,
      install_available: true,
      install_state: 'failed',
      progress: { downloaded: 2048, total: 2048, percent: 100 },
    }),
  })
  assert.ok(byD1(failed.mountEl, 'update-install-handoff'))
  assert.match(nodeText(failed.mountEl), /当前程序已保留/)
  assert.ok(byButton(failed.mountEl, 'update-install'), 'a safe failure stays retryable')

  const revoked = await mountPanel({
    status: status({
      state: 'ready',
      target,
      install_available: true,
      install_state: 'revoked',
      progress: { downloaded: 2048, total: 2048, percent: 100 },
    }),
  })
  assert.match(
    nodeText(byD1(revoked.mountEl, 'update-install-handoff')),
    /安全撤销/,
  )
  ok('update: an install request is distinct, not repeatable, and unknown results stay recoverable')
}

async function testAvailableUnresolvedBlocksDownloadWithRecoveryGuidance() {
  const stable = await mountPanel({
    status: status({
      state: 'available',
      target,
      download_available: true,
      install_state: 'needs_review',
      install_reason: 'INSTALL_RESULT_UNKNOWN',
      install_result: { status: 'unknown', code: 'INSTALL_RESULT_UNKNOWN' },
    }),
  })
  assert.equal(byButton(stable.mountEl, 'update-download'), null)
  assert.ok(byButton(stable.mountEl, 'update-check'))
  assert.equal(byD1(stable.mountEl, 'update-unavailable'), null)
  const stableAlert = byD1(stable.mountEl, 'update-install-blocked')
  assert.ok(stableAlert)
  const stableText = nodeText(stableAlert)
  assert.match(stableText, /检查更新仍可使用/)
  assert.match(stableText, /完整备份并退出应用/)
  assert.match(stableText, /KGNext-Windows-x64-Setup\.exe/)
  assert.doesNotMatch(stableText, /KGNext-Windows-x64-Preview-Setup\.exe/)
  assert.match(stableText, /updates\\staging 中的程序只是校验副本，不要启动/)
  assert.match(stableText, /保留安装目录、更新记录和备份/)

  const preview = await mountPanel({
    status: status({
      state: 'available',
      target: { ...target, channel: 'preview' },
      current: { ...status().current, channel: 'preview' },
      installed_channel: 'preview',
      check_channel: 'preview',
      download_available: true,
      install_state: 'needs_review',
      install_reason: 'INSTALL_RESULT_UNKNOWN',
      install_result: { status: 'unknown', code: 'INSTALL_RESULT_UNKNOWN' },
    }),
  })
  assert.equal(byButton(preview.mountEl, 'update-download'), null)
  const previewText = nodeText(byD1(preview.mountEl, 'update-install-blocked'))
  assert.match(previewText, /KGNext-Windows-x64-Preview-Setup\.exe/)
  assert.doesNotMatch(previewText, /KGNext-Windows-x64-Setup\.exe/)
  ok('update U1: unresolved installs block stale download flags and show concise same-channel recovery guidance')
}

async function testReadyUnresolvedSuppressesInstallAndReadyPrompts() {
  const { mountEl } = await mountPanel({
    status: status({
      state: 'ready',
      target,
      install_available: true,
      install_state: 'unknown',
      install_reason: 'INSTALL_RESULT_UNKNOWN',
      install_result: { status: 'unknown', code: 'INSTALL_RESULT_UNKNOWN' },
      progress: { downloaded: 2048, total: 2048, percent: 100 },
    }),
  })
  assert.equal(byButton(mountEl, 'update-install'), null)
  assert.equal(byD1(mountEl, 'update-ready'), null)
  assert.equal(byD1(mountEl, 'update-downloaded-note'), null)
  assert.ok(byD1(mountEl, 'update-install-blocked'))
  assert.match(nodeText(byD1(mountEl, 'update-status-install')), /上次安装结果待核对/)
  assert.doesNotMatch(nodeText(mountEl), /需要再次确认才会替换程序/)
  ok('update U1: ready unresolved state shows only recovery guidance, not ready/install prompts')
}

async function testLiveHelperIsInProgressNotImmediateOverwrite() {
  for (const state of ['available', 'ready']) {
    const { mountEl } = await mountPanel({
      status: status({
        state,
        target,
        download_available: true,
        install_available: false,
        install_state: 'needs_review',
        install_reason: 'INSTALL_HELPER_ALIVE',
        progress: { downloaded: 2048, total: 2048, percent: 100 },
      }),
    })
    assert.equal(byButton(mountEl, 'update-download'), null)
    assert.equal(byD1(mountEl, 'update-unavailable'), null)
    assert.equal(byD1(mountEl, 'update-ready'), null)
    const alert = byD1(mountEl, 'update-install-blocked')
    assert.ok(alert)
    const text = nodeText(alert)
    assert.match(text, /独立更新器仍在运行/)
    assert.doesNotMatch(text, /完整安装程序覆盖安装/)
    assert.doesNotMatch(text, /请先完整备份并退出应用/)
  }
  ok('update U1: live helper is presented as in progress, not an immediate overwrite prompt')
}

async function testUnresolvedSummaryShowsExactDetailsAndGuidesRecovery() {
  const p10 = await mountPanel({
    status: status({
      state: 'available',
      target: { ...target, channel: 'preview' },
      current: { ...status().current, channel: 'preview' },
      installed_channel: 'preview',
      check_channel: 'preview',
      download_available: true,
      install_state: 'needs_review',
      install_reason: 'INSTALL_RESULT_UNKNOWN',
      install_result: { status: 'unknown', code: 'INSTALL_PROCESS_EXITED' },
      unresolved_install: {
        target_version: '1.0.3-test.20261210v2',
        code: 'INSTALL_PROCESS_EXITED',
        updated_at: '2026-12-10T12:47:06Z',
      },
    }),
  })
  assert.equal(byButton(p10.mountEl, 'update-download'), null)
  const p10Text = nodeText(byD1(p10.mountEl, 'update-install-blocked'))
  assert.match(p10Text, /旧目标版本：v1\.0\.3-test\.20261210v2/)
  assert.match(p10Text, /旧安装时间（UTC）：2026-12-10T12:47:06Z/)
  assert.match(p10Text, /底层原因码：INSTALL_PROCESS_EXITED/)
  assert.match(p10Text, /新程序在更新器确认启动成功前已退出/)
  assert.match(p10Text, /待核对的是上次安装，当前不会启动新的安装/)
  assert.doesNotMatch(p10Text, /新包未进入安装/)
  assert.doesNotMatch(p10Text, /尚未完成安装/)
  assert.doesNotMatch(p10Text, /等待新程序页面就绪回执超时/)
  assert.match(p10Text, /检查更新仍可使用/)
  assert.match(p10Text, /完整备份并退出应用/)
  assert.match(p10Text, /覆盖原安装目录/)
  assert.match(p10Text, /原快捷方式启动/)
  assert.match(p10Text, /避免重复下载/)
  assert.match(p10Text, /KGNext-Windows-x64-Preview-Setup\.exe/)
  assert.doesNotMatch(p10Text, /KGNext-Windows-x64-Setup\.exe/)
  assert.ok(byD1(p10.mountEl, 'update-unresolved-detail'))
  assert.ok(byD1(p10.mountEl, 'update-unresolved-reason'))
  assert.ok(byD1(p10.mountEl, 'update-unresolved-action'))
  assert.match(p10Text, /^上次安装结果尚未确认/)
  assert.notEqual(
    nodeText(byD1(p10.mountEl, 'update-unresolved-reason')),
    nodeText(byD1(p10.mountEl, 'update-unresolved-action')),
  )

  const timeout = await mountPanel({
    status: status({
      state: 'ready',
      target,
      install_available: true,
      install_state: 'unknown',
      install_reason: 'INSTALL_RESULT_UNKNOWN',
      install_result: { status: 'unknown', code: 'INSTALL_READY_TIMEOUT' },
      unresolved_install: {
        target_version: '1.0.3-test.20261210v2',
        code: 'INSTALL_READY_TIMEOUT',
        updated_at: '2026-12-10T12:47:06Z',
      },
    }),
  })
  assert.equal(byD1(timeout.mountEl, 'update-ready'), null)
  assert.equal(byD1(timeout.mountEl, 'update-downloaded-note'), null)
  const timeoutText = nodeText(byD1(timeout.mountEl, 'update-install-blocked'))
  assert.match(timeoutText, /等待新程序页面就绪回执超时/)
  assert.match(timeoutText, /时限内未能确认/)
  assert.doesNotMatch(timeoutText, /新程序在更新器确认启动成功前已退出/)
  assert.doesNotMatch(timeoutText, /新包未进入安装/)
  assert.match(timeoutText, /INSTALL_READY_TIMEOUT/)
  assert.match(timeoutText, /KGNext-Windows-x64-Setup\.exe/)
  ok('update U1: unresolved summary shows target, UTC time and exact P10 exit-vs-timeout reason with same-channel guidance')
}

async function testAppWaitsForBusinessReadyBeforeReadingUpdateState() {
  const gate = deferred()
  let businessCalls = 0
  let stateCalls = 0
  const api = {
    get_bootstrap: async () => ({
      bridge_protocol: 1,
      launch_token: 'T',
      page_ticket: 'ticket-r9',
    }),
    page_ready: async (payload) => {
      assert.equal(payload.page_ticket, 'ticket-r9')
      return { accepted: true }
    },
    page_business_ready: async (payload) => {
      businessCalls += 1
      assert.equal(payload.page_ticket, 'ticket-r9')
      await gate.promise
      return { accepted: true }
    },
    get_app_identity: async () => status().current,
    get_update_state: async () => {
      stateCalls += 1
      return status({
        state: 'idle',
        install_state: 'needs_review',
        install_reason: 'INSTALL_RESULT_UNKNOWN',
        unresolved_install: {
          target_version: '1.0.3-test.20261210v2',
          code: 'INSTALL_PROCESS_EXITED',
          updated_at: '2026-12-10T12:47:06Z',
        },
      })
    },
    check_for_update: async () =>
      status({
        state: 'up_to_date',
        install_state: 'needs_review',
        install_reason: 'INSTALL_RESULT_UNKNOWN',
        unresolved_install: {
          target_version: '1.0.3-test.20261210v2',
          code: 'INSTALL_PROCESS_EXITED',
          updated_at: '2026-12-10T12:47:06Z',
        },
      }),
  }
  const { harness } = await mountApp({ api })
  const app = harness.window.__d1App
  try {
    await waitUntil(() => businessCalls === 1, 'business ready call')
    await settle()
    assert.equal(stateCalls, 0, 'update state must not be read before the business-ready ack settles')
    assert.equal(app.updateState(), null)
    gate.resolve({ accepted: true })
    await waitUntil(() => stateCalls >= 1, 'post-business update state read')
    await waitUntil(
      () => app.updateState()?.unresolved_install?.code === 'INSTALL_PROCESS_EXITED',
      'unresolved summary applied after business ready',
    )
    ok('update U1: startup waits for the page business-ready ack before reading update state')
  } finally {
    harness.unmount()
  }
}

function storageSummary(overrides = {}) {
  return {
    total_bytes: 4096,
    cleanable_bytes: 1024,
    cleaned_bytes: 0,
    total_count: 2,
    cleanable_count: 1,
    cleaned_count: 0,
    retained_count: 1,
    cache: {
      total_bytes: 2048,
      cleanable_bytes: 1024,
      cleaned_bytes: 0,
      total_count: 2,
      cleanable_count: 1,
      cleaned_count: 0,
      retained_count: 1,
    },
    backups: {
      total_bytes: 2048,
      cleanable_bytes: 0,
      cleaned_bytes: 0,
      total_count: 1,
      cleanable_count: 0,
      cleaned_count: 0,
      retained_count: 1,
    },
    busy: false,
    failed: false,
    ...overrides,
  }
}

function storageResult(summary = storageSummary(), overrides = {}) {
  return {
    ok: true,
    available: true,
    busy: false,
    failed: false,
    reason: null,
    summary,
    ...overrides,
  }
}

async function testPanelStorageStatsReadOnlyAndConfirmCancel() {
  const calls = { stats: 0, cleanup: 0 }
  const api = {
    get_update_storage_stats: async () => {
      calls.stats += 1
      return storageResult()
    },
    cleanup_update_storage: async () => {
      calls.cleanup += 1
      return storageResult(
        storageSummary({
          cleaned_bytes: 1024,
          cleaned_count: 1,
          retained_count: 1,
        }),
      )
    },
  }
  const panel = await mountPanel({ embedded: true }, api)
  await waitUntil(() => calls.stats === 1, 'initial read-only storage stats')
  await settle()
  assert.equal(calls.cleanup, 0)
  const summary = byD1(panel.mountEl, 'update-storage-summary')
  assert.ok(summary)
  assert.match(nodeText(summary), /4\.0 KB/)
  assert.match(nodeText(summary), /1\.0 KB/)
  const clean = byButton(panel.mountEl, 'update-storage-clean')
  assert.ok(clean)
  assert.equal(clean.props.disabled, false)

  clean.props.onClick({})
  await settle()
  const cancel = byButton(panel.mountEl, 'update-storage-confirm-cancel')
  const confirm = byButton(panel.mountEl, 'update-storage-confirm-button')
  assert.ok(cancel && confirm)
  cancel.props.onClick({})
  await settle()
  confirm.props.onClick({})
  await settle()
  assert.equal(calls.cleanup, 0, 'canceling confirmation must not clean')

  byButton(panel.mountEl, 'update-storage-clean').props.onClick({})
  await settle()
  byButton(panel.mountEl, 'update-storage-confirm-button').props.onClick({})
  await waitUntil(() => calls.cleanup === 1, 'confirmed cleanup call')
  await settle()
  assert.match(nodeText(byD1(panel.mountEl, 'update-storage-message')), /已释放/)
  assert.equal(byButton(panel.mountEl, 'update-storage-clean').props.disabled, true)
  assert.equal(byButton(panel.mountEl, 'update-storage-refresh').props.disabled, false)

  assert.match(nodeText(byD1(panel.mountEl, 'update-storage-total')), /3\.0 KB/)
  assert.match(nodeText(byD1(panel.mountEl, 'update-storage-cleanable')), /0 B/)
  assert.match(nodeText(byD1(panel.mountEl, 'update-storage-cleaned')), /1\.0 KB/)
  ok('update storage cleanup reduces displayed total and remaining cleanable')

  byButton(panel.mountEl, 'update-storage-clean').props.onClick({})
  await settle()
  assert.equal(calls.cleanup, 1, 'fully cleaned storage must not be cleaned again')
  ok('update storage clean cannot repeat after cleanup')

  const hiddenPanel = await mountPanel({ embedded: true, open: false }, api)
  await settle()
  assert.equal(calls.stats, 1, 'hidden embedded panel must not scan')
  assert.equal(byD1(hiddenPanel.mountEl, 'update-storage'), null)
  ok('update storage hidden panel does not scan')

  const dialog = await mountPanel({ embedded: false }, api)
  assert.equal(byD1(dialog.mountEl, 'update-storage'), null)
  assert.equal(calls.stats, 1, 'non-embedded dialog must not auto-scan')
  ok('update storage non-embedded dialog does not scan')
}

async function testPanelStorageBusyUnavailableAndStaleResponses() {
  const busyApi = {
    get_update_storage_stats: async () =>
      storageResult(storageSummary(), {
        ok: false,
        busy: true,
        reason: 'UPDATE_STORAGE_BUSY',
      }),
    cleanup_update_storage: async () => ({
      ok: false,
      available: true,
      busy: true,
      failed: false,
      reason: 'UPDATE_STORAGE_BUSY',
      summary: null,
    }),
  }
  const busyPanel = await mountPanel({ embedded: true }, busyApi)
  await settle()
  assert.match(
    nodeText(byD1(busyPanel.mountEl, 'update-storage-message')),
    /稍后重试/,
  )
  assert.equal(byButton(busyPanel.mountEl, 'update-storage-clean').props.disabled, true)

  const unavailableApi = {
    get_update_storage_stats: async () => ({
      ok: false,
      available: false,
      busy: false,
      failed: false,
      reason: 'UPDATE_STORAGE_UNAVAILABLE',
      summary: null,
    }),
  }
  const unavailablePanel = await mountPanel({ embedded: true }, unavailableApi)
  await settle()
  assert.match(
    nodeText(byD1(unavailablePanel.mountEl, 'update-storage-message')),
    /暂不支持/,
  )
  assert.equal(byD1(unavailablePanel.mountEl, 'update-storage-summary'), null)
  assert.equal(byButton(unavailablePanel.mountEl, 'update-storage-clean').props.disabled, true)

  const oldHostPanel = await mountPanel({ embedded: true }, {})
  await settle()
  assert.match(
    nodeText(byD1(oldHostPanel.mountEl, 'update-storage-message')),
    /暂不支持/,
  )
  assert.equal(byButton(oldHostPanel.mountEl, 'update-storage-clean').props.disabled, true)

  const retainedApi = {
    get_update_storage_stats: async () =>
      storageResult(
        storageSummary({
          total_bytes: 8192,
          cleanable_bytes: 0,
          cleanable_count: 0,
          retained_count: 2,
        }),
      ),
  }
  const retainedPanel = await mountPanel({ embedded: true }, retainedApi)
  await settle()
  assert.match(nodeText(byD1(retainedPanel.mountEl, 'update-storage-total')), /8\.0 KB/)
  const retainNote = nodeText(byD1(retainedPanel.mountEl, 'update-storage-retain-note'))
  assert.match(retainNote, /已核验的旧程序副本会全部清理/)
  assert.match(retainNote, /需要旧版时，请自行从 GitHub Releases 下载/)
  assert.match(retainNote, /未安装的下载和已解决的失败缓存超过 7 天后才会清理/)
  assert.doesNotMatch(retainNote, /保留最近一份可用旧程序/)
  assert.match(nodeText(retainedPanel.mountEl), /不会删除教师档案、照片或教师备份/)
  assert.equal(byButton(retainedPanel.mountEl, 'update-storage-clean').props.disabled, true)

  let resolveStats
  const pending = new Promise((resolve) => {
    resolveStats = resolve
  })
  let calls = 0
  const slowApi = {
    get_update_storage_stats: async () => {
      calls += 1
      return pending
    },
  }
  const slowPanel = await mountPanel({ embedded: true }, slowApi)
  assert.equal(calls, 1)
  slowPanel.harness.unmount()
  resolveStats(storageResult())
  await settle()
  assert.equal(byD1(slowPanel.mountEl, 'update-storage-total'), null)
  ok('update storage busy and unavailable states stay bounded')
}

const tests = [
  testReadyInstallConfirmation,
  testAvailableUnresolvedBlocksDownloadWithRecoveryGuidance,
  testReadyUnresolvedSuppressesInstallAndReadyPrompts,
  testLiveHelperIsInProgressNotImmediateOverwrite,
  testUnresolvedSummaryShowsExactDetailsAndGuidesRecovery,
  testAppWaitsForBusinessReadyBeforeReadingUpdateState,
  testAvailableShowsTargetAndDownload,
  testDownloadingProgressAndCancel,
  testProgressAndCloseStayVisibleWhileDownloading,
  testVerifyingAndReadyShowClearBytesAndInstallState,
  testInstallRequestedIsDistinctAndNotRepeatable,
  testPanelShowsLastInstallFailureIndependentOfState,
  testFailedAndUnconfiguredStates,
  testNoReleaseAndUnavailableDownload,
  testAppStartupCheckPromptsAvailable,
  testSettingsCheckAlwaysChecksRemoteInline,
  testAppPromptsInstallFailureOncePerPlan,
  testAppNetworkFailureKeepsLocalInstallFailure,
  testAppOrdinaryFailedCheckKeepsLocalDigest,
  testAppDelayedCheckShowsLocalFailureFirst,
  testAppExplicitNullClearsLocalFailure,
  testAppDoesNotPromptReachedFailureTarget,
  testAppStartupKeepsPollingThroughMetadataChecking,
  testAppPanelCloseKeepsPollingInFlight,
  testAppUnmountIgnoresLateCheck,
  testAppUnmountDuringLocalReadStartsNoDiscovery,
  testAppManualActionSupersedesStartupDiscovery,
  testAppLateRefreshResponseIgnored,
  testAppCanceledCloseRevokesInstallIntent,
  testAppEchoesUpdatePlanInPageReady,
  testAppInstallIntentOnlyAfterHostAccepts,
  testAppInstallRejectedClearsIntent,
  testPanelShowsInstalledAndCheckChannelsSeparately,
  testPanelChannelSwitchDisabledWhileBusyOrHandoff,
  testPanelPreviewAndIncompleteStates,
  testPanelStableBelowInstalledNotice,
  testAppChannelSwitchDropsTargetAndIgnoresOldRefresh,
  testPanelLocksAllEntriesWhileSwitchCommits,
  testAppSwitchCommitLocksCheckDownloadAndInstall,
  testAppSwitchBridgeFailureReconcilesActualHostChannel,
  testPanelSwitchUnknownHidesOldTargetAndOffersRecovery,
  testAppSwitchAndReadLossClearsTargetUntilRecovery,
  testAppSwitchFailureReadsExactOldStateNormally,
  testPanelBlocksOnlyProvenIncompatibleHelper,
  testPanelExplainsMetadataInstallFailure,
  testPanelShowsHelperVersionOnlyForKnownIncompatibleTarget,
  testPanelStorageStatsReadOnlyAndConfirmCancel,
  testPanelStorageBusyUnavailableAndStaleResponses,
]

for (const test of tests) {
  console.log(`- ${test.name}`)
  await test()
}

console.log(`OK ${passed} D3-U U1 update panel checks`)
