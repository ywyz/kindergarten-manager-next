/**
 * 2026-11-26 backup/restore error alert rendering regression.
 *
 * Real-Edge acceptance found the backup-error alert rendering the outcome
 * sentence twice: the host failure message already ends with 「当前档案未更改」
 * and the panel unconditionally appended the same sentence as description.
 * Restart-pending host codes (RESTORE_RESTART_REQUIRED / RECOVERY_REQUIRED /
 * STATE_UNKNOWN) additionally made the panel assert 已被替换 even though the
 * outcome is genuinely unknown until the restart check.
 *
 * This mounts the REAL BackupRestorePanel SFC through vue's custom renderer
 * with a tiny DOM and drives a full restore click flow against a fake typed
 * host, then asserts the rendered backup-error title/description pairs.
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
const panelFile = path.join(d1Dir, 'views', 'BackupRestorePanel.vue')
const panelSource = fs.readFileSync(panelFile, 'utf8')

let passed = 0
function ok(name) {
  passed += 1
  console.log(`  ok - ${name}`)
}
function createMiniDom() {
  const make = (type, extra = {}) => ({
    type, tag: null, text: '', props: {}, children: [], parent: null, style: {},
    ...extra,
  })
  const root = make('root')
  const ops = {
    createElement: (tag) => make('element', { tag }),
    createText: (text) => make('text', { text }),
    createComment: (text) => make('comment', { text }),
    setText: (node, text) => { node.text = text },
    setElementText: (node, text) => { node.text = text; node.children = [] },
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
      if (key === 'style') {
        Object.assign(el.style ?? (el.style = {}), next ?? {})
        return
      }
      el.props[key] = next
    },
  }
  return { root, ops }
}

function walk(node, visit) {
  visit(node)
  for (const child of node.children ?? []) walk(child, visit)
}

function findButton(root, name) {
  let found = null
  walk(root, (node) => {
    if (found) return
    if (node.tag === 'button' && node.props['data-d1'] === name) found = node
  })
  return found
}

function findAlert(root, name) {
  let found = null
  walk(root, (node) => {
    if (found) return
    if (node.tag === 'div' && node.props['data-d1'] === name) found = node
  })
  return found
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
    this.moduleCache = new Map()
  }
  _require(spec, fromFile) {
    if (Object.prototype.hasOwnProperty.call(this.overrides, spec)) {
      return this.overrides[spec]
    }
    if (spec === 'vue') return vue
    if (spec === 'element-plus') return { ElMessage: () => {} }
    if (spec.endsWith('.vue')) return {}
    const file = resolveTsFile(spec, fromFile)
    if (!file) throw new Error(`cannot resolve "${spec}" from ${fromFile}`)
    if (this.moduleCache.has(file)) return this.moduleCache.get(file)
    const js = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2022,
        esModuleInterop: true,
      },
    }).outputText
    const module = { exports: {} }
    vm.runInNewContext(
      js,
      {
        module, exports: module.exports,
        require: (s) => this._require(s, file),
        console, Date, JSON, Math, Promise, setTimeout, clearTimeout,
        btoa, atob, TextEncoder,
        crypto: { randomUUID: () => 'req-test' },
        window: { addEventListener() {}, removeEventListener() {} },
      },
      { filename: file },
    )
    this.moduleCache.set(file, module.exports)
    return module.exports
  }
}
const ElAlert = {
  props: { type: String, title: String, description: String, closable: Boolean },
  setup: (props, { slots, attrs }) => () =>
    vue.h(
      'div',
      { ...attrs, 'data-alert-type': props.type ?? '', 'data-alert-title': props.title ?? '', 'data-alert-desc': props.description ?? '' },
      [slots.default?.()],
    ),
}
const ElButton = {
  props: { disabled: Boolean, loading: Boolean, type: String },
  emits: ['click'],
  setup: (props, { slots, emit, attrs }) => () =>
    vue.h(
      'button',
      { ...attrs, disabled: !!props.disabled, onClick: (e) => { if (!props.disabled) emit('click', e) } },
      slots.default?.(),
    ),
}
const ElInput = {
  props: { modelValue: { default: '' }, disabled: Boolean, type: String, placeholder: String },
  emits: ['update:modelValue'],
  setup: (props, { attrs, emit }) => () =>
    vue.h('input', { ...attrs, value: props.modelValue ?? '', disabled: !!props.disabled }),
}
const ElDialog = {
  props: { open: Boolean, title: String },
  setup: (_p, { slots }) => () => vue.h('div', null, slots.default?.()),
}
const ElCheckbox = {
  props: { modelValue: Boolean, disabled: Boolean },
  emits: ['update:modelValue'],
  setup: (_p, { slots }) => () => vue.h('label', null, slots.default?.()),
}
const ElRadio = {
  props: { value: String, disabled: Boolean },
  setup: (_p, { slots }) => () => vue.h('label', null, slots.default?.()),
}
const ElRadioGroup = {
  props: { modelValue: String },
  emits: ['update:modelValue'],
  setup: (_p, { slots }) => () => vue.h('div', null, slots.default?.()),
}
const ElProgress = { props: { percentage: Number }, setup: () => () => vue.h('div') }
const ElSwitch = {
  props: { modelValue: Boolean, disabled: Boolean },
  emits: ['update:modelValue'],
  setup: (_p, { attrs }) => () => vue.h('span', attrs),
}
const ElResult = {
  props: { icon: String, title: String, subTitle: String },
  setup: (props) => () => vue.h('div', { 'data-result-title': props.title ?? '' }),
}
function makeHost() {
  const calls = []
  let currentStatus = null
  return {
    calls,
    setStatus: (value) => { currentStatus = value },
    host: {
      getStartupMaintenanceState: async () => ({ state: 'ready' }),
      chooseRestoreSource: async () => ({
        ok: true,
        selection: { selectionId: 'sel-1', displayName: 'backup.kgmbackup', encrypted: true },
      }),
      startRestoreVerify: async (input) => {
        calls.push({ name: 'startRestoreVerify', input })
        return { requestId: input.requestId, operationId: 'restore-op', generation: 1 }
      },
      queryMaintenance: async () =>
        currentStatus ? { state: 'found', status: currentStatus } : { state: 'unknown' },
      cancelMaintenance: async () => ({ accepted: true, state: 'cancelled' }),
    },
  }
}

function statusOf(overrides = {}) {
  return {
    requestId: 'req-test', operationId: 'restore-op', generation: 1,
    kind: 'restore', ...overrides,
  }
}

function continuityOf(overrides = {}) {
  return {
    available: true,
    state: 'covered',
    local_change_seq: 7,
    covered_change_seq: 7,
    has_unuploaded_changes: false,
    confirmed_upload_at: '2026-12-31T12:00:00Z',
    adopted_at: null,
    upload_unknown: false,
    uploading: false,
    restore_pending: false,
    config_pending: false,
    last_local_backup_at: '2026-12-31T11:00:00Z',
    last_plan_success_at: '2026-12-31T02:00:00Z',
    last_failure: null,
    reasons: [],
    ...overrides,
  }
}

function loadPanel() {
  const source = fs.readFileSync(panelFile, 'utf8')
  const { descriptor } = parse(source, { filename: panelFile })
  assert.ok(descriptor.template, 'BackupRestorePanel template missing')
  const script = compileScript(descriptor, { id: 'BackupRestorePanel.vue' })
  const template = compileTemplate({
    source: descriptor.template.content,
    filename: panelFile,
    id: 'BackupRestorePanel.vue',
    compilerOptions: {
      mode: 'function',
      bindingMetadata: script.bindings,
      isTS: true,
      expressionPlugins: ['typescript'],
    },
  })
  assert.equal(template.errors.length, 0, String(template.errors))
  const transpile = (text) =>
    ts.transpileModule(text, {
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2022,
        esModuleInterop: true,
      },
    }).outputText
  const harness = new Harness()
  const scriptModule = { exports: {} }
  vm.runInNewContext(
    transpile(script.content),
    {
      module: scriptModule,
      exports: scriptModule.exports,
      require: (spec) => harness._require(spec, panelFile),
      console,
      Date,
      JSON,
      Math,
      Number,
      Promise,
      Set,
      setTimeout,
      clearTimeout,
      btoa,
      atob,
      TextEncoder,
      crypto: { randomUUID: () => 'req-test' },
      window: { addEventListener() {}, removeEventListener() {} },
    },
    { filename: panelFile },
  )
  const component = scriptModule.exports.default
  const renderModule = { exports: {} }
  const render = new Function(
    'Vue',
    'require',
    'module',
    'exports',
    transpile(template.code),
  )(
    vue,
    (name) => {
      if (name === 'vue') return vue
      throw new Error(`unexpected template require ${name}`)
    },
    renderModule,
    renderModule.exports,
  )
  component.render = render
  return component
}

function textOf(node) {
  if (!node || node.type === 'comment') return ''
  let out = typeof node?.text === 'string' ? node.text : ''
  for (const child of node?.children ?? []) out += textOf(child)
  return out
}

function continuityRenderedText(root) {
  const block = findData(root, 'backup-continuity')
  const alert = findData(root, 'backup-continuity-state')
  return [
    block ? textOf(block) : '',
    alert?.props?.['data-alert-title'] ?? '',
    alert?.props?.['data-alert-desc'] ?? '',
  ].join(' ')
}

function findData(root, name) {
  let found = null
  walk(root, (node) => {
    if (found) return
    if (node.props && node.props['data-d1'] === name) found = node
  })
  return found
}

async function settleRender() {
  for (let index = 0; index < 3; index += 1) {
    await Promise.resolve()
    await new Promise((resolve) => setTimeout(resolve, 0))
    await vue.nextTick()
  }
}

async function mountRendered(props = {}) {
  const component = loadPanel()
  const { root, ops } = createMiniDom()
  const mountEl = {
    type: 'element', tag: 'div', text: '', props: {}, children: [], parent: null, style: {},
  }
  const emitted = []
  const reactiveProps = vue.reactive({
    open: true,
    mode: 'settings',
    host: makeHost().host,
    frozen: false,
    embedded: false,
    view: 'all',
    ...props,
  })
  const renderer = vue.createRenderer(ops)
  const app = renderer.createApp({
    render: () =>
      vue.h(component, {
        ...reactiveProps,
        'onUpdate:open': (value) => emitted.push(['update:open', value]),
        onBusy: (value) => emitted.push(['busy', value]),
        onBlocking: (value) => emitted.push(['blocking', value]),
        onCompleted: (value) => emitted.push(['completed', value]),
        onRecovered: () => emitted.push(['recovered']),
      }),
  })
  app.component('el-dialog', ElDialog)
  app.component('el-alert', ElAlert)
  app.component('el-button', ElButton)
  app.component('el-input', ElInput)
  app.component('el-checkbox', ElCheckbox)
  app.component('el-radio', ElRadio)
  app.component('el-radio-group', ElRadioGroup)
  app.component('el-progress', ElProgress)
  app.component('el-result', ElResult)
  app.component('el-switch', ElSwitch)
  app.mount(mountEl)
  await settleRender()
  return {
    root: mountEl,
    app,
    props: reactiveProps,
    emitted,
    text: () => textOf(mountEl),
  }
}

async function testContinuityStatusRendersCompactAndConservativeWithoutLeaks() {
  const longText = 'RENDER_LONG_SENTINEL_' + 'k'.repeat(18000)
  const sentinels = [
    'RENDER_DEVICE_SENTINEL',
    'RENDER_TARGET_SENTINEL',
    'RENDER_ACCOUNT_SENTINEL',
    'RENDER_PATH_SENTINEL',
    'RENDER_RAW_ERROR_SENTINEL',
    'RENDER_LONG_SENTINEL_',
  ]
  const host = {
    ...makeHost().host,
    getBackupContinuityStatus: async () =>
      continuityOf({
        adopted_at: '2026-12-30T08:30:00Z',
        device_id: 'RENDER_DEVICE_SENTINEL',
        target: 'RENDER_TARGET_SENTINEL',
        account: 'RENDER_ACCOUNT_SENTINEL',
        path: 'C:/RENDER_PATH_SENTINEL',
        raw_error: 'RENDER_RAW_ERROR_SENTINEL ' + longText,
      }),
  }
  const mounted = await mountRendered({ host })
  const stateAlert = findData(mounted.root, 'backup-continuity-state')
  assert.ok(stateAlert, 'continuity state alert renders')
  assert.equal(
    stateAlert.props['data-alert-title'],
    '本机已保存内容已备份到此 WebDAV 目标',
  )
  const unsaved = findData(mounted.root, 'backup-unsaved-notice')
  assert.ok(unsaved, 'unsaved notice renders')
  const unsavedText = textOf(unsaved)
  assert.match(unsavedText, /未保存输入不会进入备份/)
  assert.match(unsavedText, /未保存保护/)
  const block = continuityRenderedText(mounted.root)
  assert.ok(block.length < 320, `rendered status block too long: ${block.length}`)
  assert.match(block, /本机保存位置：7；目标确认位置：7/)
  assert.match(block, /最近确认上传：/)
  assert.match(block, /可信采用：/)
  assert.match(block, /本地备份成功：/)
  assert.match(block, /自动计划成功：/)
  assert.doesNotMatch(block, /同步|远端最新|当前 WebDAV 目标）|不等于本机上传成功|不代表已上传到 WebDAV/)
  assert.doesNotMatch(block, /2026-12-31T12:00:00Z|GMT|UTC/)
  const allText = mounted.text()
  for (const sentinel of sentinels) {
    assert.equal(allText.includes(sentinel), false, `rendered sentinel leaked: ${sentinel}`)
  }
  mounted.app.unmount()

  // Cleared/unconfigured real-like DTO: old time is historical only, unrelated
  // local/plan success stays visible, no affirmative unuploaded copy.
  const unconfiguredHost = {
    ...makeHost().host,
    getBackupContinuityStatus: async () =>
      continuityOf({
        state: 'unconfigured',
        covered_change_seq: null,
        has_unuploaded_changes: true,
        confirmed_upload_at: '2026-12-31T12:04:59Z',
        last_local_backup_at: '2026-12-31T11:00:00Z',
        last_plan_success_at: '2026-12-31T02:00:00Z',
        reasons: ['CONTINUITY_TARGET_UNCONFIGURED'],
      }),
  }
  const unconfigured = await mountRendered({ host: unconfiguredHost })
  const configAlert = findData(unconfigured.root, 'backup-continuity-state')
  assert.ok(configAlert)
  assert.equal(configAlert.props['data-alert-title'], '尚未配置 WebDAV 目标')
  const configBlock = continuityRenderedText(unconfigured.root)
  assert.match(configBlock, /此前记录：确认上传 /)
  assert.equal(configBlock.includes('最近确认上传'), false)
  assert.equal(configBlock.includes('目标确认位置'), false)
  assert.match(configBlock, /本地备份成功：/)
  assert.match(configBlock, /自动计划成功：/)
  assert.equal(configBlock.includes('未上传'), false)
  assert.equal(configBlock.includes('尚未上传'), false)
  unconfigured.app.unmount()

  // Size-only unknown upload: pending, not "definitely unuploaded"; no success.
  const unknownHost = {
    ...makeHost().host,
    getBackupContinuityStatus: async () =>
      continuityOf({
        state: 'unknown',
        local_change_seq: 7,
        covered_change_seq: 6,
        has_unuploaded_changes: true,
        upload_unknown: true,
        last_failure: {
          at: '2026-12-31T12:10:00Z',
          code: 'BACKUP_UPLOAD_SIZE_ONLY',
        },
        reasons: ['UPLOAD_RESULT_UNKNOWN'],
      }),
  }
  const unknown = await mountRendered({ host: unknownHost })
  const unknownAlert = findData(unknown.root, 'backup-continuity-state')
  assert.ok(unknownAlert)
  assert.notEqual(
    unknownAlert.props['data-alert-title'],
    '本机已保存内容已备份到当前 WebDAV 目标',
  )
  assert.match(unknownAlert.props['data-alert-title'], /待核对/)
  const unknownBlock = continuityRenderedText(unknown.root)
  assert.match(unknownBlock, /有已保存修改未获确认/)
  assert.match(unknownBlock, /上传结果待核对/)
  assert.match(unknownBlock, /仅确认文件大小/)
  assert.equal(unknownBlock.includes('未上传'), false)
  assert.equal(unknownBlock.includes('尚未上传'), false)
  assert.equal(unknownBlock.includes('BACKUP_UPLOAD_SIZE_ONLY'), false)
  assert.equal(unknownBlock.includes('已备份到'), false)
  assert.equal(unknownBlock.includes('已覆盖'), false)
  unknown.app.unmount()

  // Fault/corrupt/contradictory/long inputs never render success or raw text.
  const badCases = [
    {
      key: 'missingProof',
      raw: continuityOf({ confirmed_upload_at: null, adopted_at: null }),
      headline: /待核对/,
    },
    {
      key: 'error',
      raw: continuityOf({
        error: { code: 'CONTINUITY_LEDGER_UNAVAILABLE', message: longText },
      }),
      headline: /覆盖记录不可读/,
    },
    {
      key: 'corruptReason',
      raw: continuityOf({ reasons: ['CONTINUITY_LEDGER_CORRUPT'] }),
      headline: /覆盖记录损坏/,
    },
    {
      key: 'kGreater',
      raw: continuityOf({ local_change_seq: 6, covered_change_seq: 8 }),
      headline: /待核对/,
    },
    {
      key: 'garbage',
      raw: continuityOf({
        state: longText,
        confirmed_upload_at: longText,
        last_failure: { at: longText, code: longText },
        reasons: [longText, 'CONTINUITY_RAW_SECRET'],
      }),
      headline: /待核对/,
    },
  ]
  for (const item of badCases) {
    const badHost = {
      ...makeHost().host,
      getBackupContinuityStatus: async () => item.raw,
    }
    const rendered = await mountRendered({ host: badHost })
    const alert = findData(rendered.root, 'backup-continuity-state')
    assert.ok(alert, item.key)
    assert.notEqual(
      alert.props['data-alert-title'],
      '本机已保存内容已备份到当前 WebDAV 目标',
      item.key,
    )
    assert.match(alert.props['data-alert-title'], item.headline, item.key)
    const blockText = continuityRenderedText(rendered.root)
    assert.equal(blockText.includes('RENDER_LONG_SENTINEL_'), false, item.key)
    assert.equal(blockText.includes('RENDER_RAW_ERROR_SENTINEL'), false, item.key)
    assert.equal(blockText.includes('CONTINUITY_LEDGER_CORRUPT'), false, item.key)
    assert.equal(blockText.includes('CONTINUITY_RAW_SECRET'), false, item.key)
    assert.equal(blockText.includes('已备份到'), false, item.key)
    assert.equal(blockText.includes('已覆盖'), false, item.key)
    if (item.key === 'kGreater') {
      assert.equal(blockText.includes('目标确认位置'), false)
      assert.equal(blockText.includes('确认位置：8'), false)
    }
    rendered.app.unmount()
  }

  // Initial setup does not read or render a whole history block.
  let setupReads = 0
  const setupHost = {
    ...makeHost().host,
    getBackupContinuityStatus: async () => {
      setupReads += 1
      return continuityOf()
    },
  }
  const setup = await mountRendered({
    mode: 'setup',
    view: 'all',
    embedded: false,
    host: setupHost,
  })
  assert.equal(setupReads, 0, 'setup mode must not read continuity history')
  assert.equal(findData(setup.root, 'backup-continuity'), null)
  assert.ok(findButton(setup.root, 'backup-restore'))
  setup.app.unmount()

  // Missing capability in settings degrades conservatively and keeps controls.
  const oldMounted = await mountRendered({
    host: makeHost().host,
    mode: 'settings',
  })
  const oldAlert = findData(oldMounted.root, 'backup-continuity-state')
  assert.ok(oldAlert)
  assert.match(oldAlert.props['data-alert-title'], /无法读取备份状态/)
  assert.ok(findButton(oldMounted.root, 'backup-restore'))
  oldMounted.app.unmount()
  ok('continuity status renders compactly and conservatively without leaking raw fields')
}

async function testContinuityFailAfterCoveredRender() {
  let reads = 0
  const host = {
    ...makeHost().host,
    getBackupContinuityStatus: async () => {
      reads += 1
      if (reads === 1) {
        return continuityOf({
          confirmed_upload_at: '2026-12-31T12:07:00Z',
          last_local_backup_at: '2026-12-31T12:06:00Z',
          last_plan_success_at: '2026-12-31T12:07:05Z',
        })
      }
      throw new Error('RENDER_FAIL_AFTER_COVERED')
    },
  }
  const mounted = await mountRendered({
    host,
    mode: 'settings',
    view: 'webdav-backup',
    embedded: true,
  })
  const first = findData(mounted.root, 'backup-continuity-state')
  assert.ok(first)
  assert.equal(first.props['data-alert-title'], '本机已保存内容已备份到此 WebDAV 目标')
  mounted.props.view = 'schedule'
  await settleRender()
  assert.equal(reads, 2)
  const failed = findData(mounted.root, 'backup-continuity-state')
  assert.ok(failed)
  assert.equal(failed.props['data-alert-type'], 'warning')
  assert.equal(failed.props['data-alert-title'], '状态读取失败，当前待核对')
  const block = continuityRenderedText(mounted.root)
  assert.equal(block.includes('已备份到'), false)
  assert.equal(block.includes('已覆盖'), false)
  assert.equal(block.includes('目标确认位置'), false)
  assert.equal(block.includes('本机保存位置'), false)
  assert.equal(block.includes('RENDER_FAIL_AFTER_COVERED'), false)
  assert.match(block, /上次读取：/)
  assert.match(block, /确认上传 /)
  assert.match(block, /本地备份成功 /)
  assert.match(block, /自动计划成功 /)
  mounted.app.unmount()
  ok('failed refresh after covered renders pending and historical facts only, never green/K')
}

async function testRestoreErrorAlertDescriptionStaysHonest() {
  const fake = makeHost()
  fake.host.chooseRestoreSource = async () => ({
    ok: true,
    selection: { selectionId: 'sel-1', displayName: 'backup.kgmbackup', encrypted: false },
  })
  fake.setStatus(
    statusOf({
      phase: 'error',
      preview: null,
      error: {
        code: 'RESTORE_FAILED',
        message: '恢复失败，当前档案未更改',
        committed: false,
        next_action: 'retry',
      },
    }),
  )
  const mounted = await mountRendered({ host: fake.host, mode: 'settings' })
  const restoreButton = findButton(mounted.root, 'backup-restore')
  assert.ok(restoreButton, 'restore button rendered')
  restoreButton.props.onClick({})
  await settleRender()
  // Polling interval is 350ms; wait one deterministic poll tick.
  await new Promise((resolve) => setTimeout(resolve, 430))
  await settleRender()
  await settleRender()
  const errorAlert = findAlert(mounted.root, 'backup-error')
  assert.ok(errorAlert, 'backup-error alert rendered')
  assert.equal(errorAlert.props['data-alert-title'], '恢复失败，当前档案未更改')
  assert.equal(
    errorAlert.props['data-alert-desc'],
    '',
    'host message already states the archive is unchanged; do not repeat it',
  )
  mounted.app.unmount()
  ok('restore error alert description stays honest with the compact continuity section present')
}

async function main() {
  await testContinuityStatusRendersCompactAndConservativeWithoutLeaks()
  await testContinuityFailAfterCoveredRender()
  await testRestoreErrorAlertDescriptionStaysHonest()
  console.log(`\n${passed} passed`)
}

main().catch((error) => {
  console.error(error)
  process.exit(1)
})
