/**
 * WD5 G2 page batch regressions: real restricted bridge, workbench
 * verify/continue actions, continuation hand-off and preview confirmation.
 * Synthetic only: no network, native window, real file or credential.
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import vm from 'node:vm'
import { fileURLToPath } from 'node:url'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import * as vue from 'vue'
import ts from 'typescript'

const d1Dir = path.dirname(fileURLToPath(import.meta.url))
const panelFile = path.join(d1Dir, 'views', 'BackupRestorePanel.vue')
const componentFile = path.join(d1Dir, 'components', 'BackupWorkbenchStatus.vue')
const { createBackupRestoreHost } = await import('./bridge.ts')
const wb = await import('./backupWorkbench.ts')
const bm = await import('./backupMaintenance.ts')

let passed = 0
const failures = []
async function check(name, fn) {
  try {
    await fn()
    passed += 1
    console.log(`  ok - ${name}`)
  } catch (err) {
    failures.push({ name, err })
    console.log(`  FAIL - ${name}`)
  }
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

async function flush() {
  await Promise.resolve()
  await new Promise((resolve) => setTimeout(resolve, 0))
  await vue.nextTick()
}

function installApi(api) {
  globalThis.window = { pywebview: { api } }
}

function bridgeStatus(overrides = {}) {
  return {
    request_id: 'req-1',
    operation_id: 'op-1',
    generation: 3,
    kind: 'restore',
    phase: 'preview',
    progress: null,
    preview: null,
    protection: null,
    error: null,
    cancel_requested: false,
    stale: false,
    reopened: false,
    warnings: [],
    ...overrides,
  }
}

function workbenchRaw(overrides = {}) {
  return {
    available: true,
    configured: true,
    consented: true,
    empty_root_confirmed: true,
    has_trusted_base: true,
    scope_code: 'scope_0123456789abcdef01234567',
    main_status: 'external_clue',
    main_text: 'RAW_SENTINEL_MAIN',
    main_detail: 'RAW_SENTINEL_DETAIL',
    parallel: [],
    local_change_seq: 1,
    covered_change_seq: 1,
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
    first_backup_required: false,
    last_confirmed_upload_at: null,
    last_confirmed_upload_trigger: null,
    adopted_at: null,
    last_local_backup_at: null,
    last_plan_success_at: null,
    last_local_save_at: null,
    last_check_at: '2027-01-02T13:00:00.000000Z',
    last_check_completed_at: '2027-01-02T13:00:00.000000Z',
    last_check_state: 'blocked',
    last_check_result: 'needs_wd3',
    last_check_reason: 'PACKAGE_UNVERIFIED',
    last_failure: null,
    relation: { classification: 'unknown', reason: 'PACKAGE_UNVERIFIED', branch_count: 0 },
    check_id: 'check0123456789abcdef',
    view_revision: 'rev_0123456789abcdef',
    actions: {
      manual_check: { available: true },
      target_consent: { available: false, binding: null },
      empty_target_root: { available: false, binding: null },
      verify_remote: { available: true, binding: 'verifyBinding_12345678' },
      continue_work: { available: false, binding: null },
    },
    ...overrides,
  }
}

function successorRaw(overrides = {}) {
  return workbenchRaw({
    main_status: 'remote_successor',
    last_check_state: 'blocked',
    last_check_result: 'needs_wd3',
    last_check_reason: 'UNIQUE_SUCCESSOR',
    relation: {
      classification: 'remote_successor',
      reason: 'UNIQUE_SUCCESSOR',
      branch_count: 1,
    },
    actions: {
      manual_check: { available: true },
      target_consent: { available: false, binding: null },
      empty_target_root: { available: false, binding: null },
      verify_remote: { available: false, binding: null },
      continue_work: { available: true, binding: 'continueBinding_12345678' },
    },
    ...overrides,
  })
}

async function testBridgeContinuationContract() {
  const calls = []
  const binding = 'verifyBinding_12345678'
  installApi({
    async verify_backup_workbench_remote(payload) {
      calls.push(['verify', payload])
      if (payload.password === 'right-password') {
        return {
          ok: true,
          verified: true,
          state: 'successor',
          password_required: false,
        }
      }
      return {
        ok: true,
        verified: false,
        state: 'password_required',
        password_required: true,
      }
    },
    async start_backup_workbench_continuation(payload) {
      calls.push(['continue', payload])
      return {
        ok: true,
        request_id: 'wd5-continue-opaque',
        operation_id: 'op-cont-1',
        generation: 7,
      }
    },
  })
  const host = createBackupRestoreHost()
  assert.equal(typeof host.verifyBackupWorkbenchRemote, 'function')
  assert.equal(typeof host.startBackupWorkbenchContinuation, 'function')
  assert.deepEqual(await host.verifyBackupWorkbenchRemote({ binding }), {
    ok: true,
    verified: false,
    state: 'password_required',
    password_required: true,
  })
  assert.equal(Object.prototype.hasOwnProperty.call(calls[0][1], 'password'), false)
  assert.deepEqual(await host.verifyBackupWorkbenchRemote({ binding, password: 'right-password' }), {
    ok: true,
    verified: true,
    state: 'successor',
    password_required: false,
  })
  assert.deepEqual(calls[1][1], { binding, password: 'right-password' })
  assert.deepEqual(await host.startBackupWorkbenchContinuation({ binding }), {
    ok: true,
    ref: {
      requestId: 'wd5-continue-opaque',
      operationId: 'op-cont-1',
      generation: 7,
    },
  })
  assert.deepEqual(calls.at(-1), ['continue', { binding }])

  // Host messages are never copied into action errors; old hosts lose shortcut.
  installApi({
    async verify_backup_workbench_remote() {
      return { error: { code: 'WEBDAV_SCOPE_CHANGED', message: 'RAW_SENTINEL_ERR' } }
    },
    async start_backup_workbench_continuation() {
      return { error: { code: 'RESTORE_BUSY', message: 'RAW_SENTINEL_ERR' } }
    },
  })
  const failing = createBackupRestoreHost()
  const verifyError = await failing.verifyBackupWorkbenchRemote({ binding })
  assert.equal(verifyError.ok, false)
  assert.equal(verifyError.error.code, 'WEBDAV_SCOPE_CHANGED')
  assert.equal(JSON.stringify(verifyError).includes('RAW_SENTINEL_ERR'), false)
  const continueError = await failing.startBackupWorkbenchContinuation({ binding })
  assert.equal(continueError.ok, false)
  assert.equal(continueError.error.code, 'RESTORE_BUSY')
  assert.equal(JSON.stringify(continueError).includes('RAW_SENTINEL_ERR'), false)

  installApi({})
  const oldHost = createBackupRestoreHost()
  const oldVerify = await oldHost.verifyBackupWorkbenchRemote({ binding })
  assert.equal(oldVerify.ok, false)
  assert.equal(oldVerify.error.code, 'BRIDGE_NOT_READY')
  const oldContinue = await oldHost.startBackupWorkbenchContinuation({ binding })
  assert.equal(oldContinue.ok, false)
  assert.equal(oldContinue.error.code, 'BRIDGE_NOT_READY')
  const oldStatus = await oldHost.getBackupWorkbenchStatus()
  assert.equal(oldStatus.available, false)
  assert.equal(oldStatus.main_status, 'unavailable')
}

async function testBridgePreviewCountsAndWarnings() {
  installApi({
    async query_maintenance() {
      return {
        state: 'found',
        status: bridgeStatus({
          preview: {
            preview_id: 'preview-token',
            package_name: 'backup.kgmbackup',
            created_at: '2027-01-02T12:00:00Z',
            app_version: '1.0.3',
            source_revision: '0029',
            target_revision: '0032',
            counts: {
              daily_plans: 4,
              observations: 5,
              assets: 6,
              listening_records: 7,
              listening_assets: 8,
            },
            profile_present: false,
            credential_configured: true,
            credential_ready: false,
            warnings: ['legacy_schema_migrated', 'RAW_SENTINEL_WARNING'],
          },
          warnings: ['continuity_state_pending', 'RAW_SENTINEL_WARNING'],
        }),
      }
    },
  })
  const host = createBackupRestoreHost()
  const found = await host.queryMaintenance({ requestId: 'r' })
  assert.equal(found.state, 'found')
  const preview = found.status.preview
  assert.deepEqual(preview.counts, {
    plans: 4,
    observations: 5,
    photos: 6,
    listeningRecords: 7,
    listeningPhotos: 8,
  })
  assert.equal(preview.profilePresent, false)
  assert.equal(preview.credentialConfigured, true)
  assert.equal(preview.credentialReady, false)
  assert.equal(preview.sourceRevision, '0029')
  assert.equal(preview.targetRevision, '0032')
  assert.deepEqual(preview.warnings, ['legacy_schema_migrated'])
  assert.deepEqual(found.status.warnings, ['continuity_state_pending'])

  installApi({
    async query_maintenance() {
      return {
        state: 'found',
        status: bridgeStatus({
          preview: {
            preview_id: 'p',
            counts: { daily_plans: 0 },
          },
        }),
      }
    },
  })
  const sparse = await createBackupRestoreHost().queryMaintenance({ requestId: 'r2' })
  assert.deepEqual(sparse.status.preview.counts, { plans: 0 })
  assert.equal('photos' in sparse.status.preview.counts, false)
  assert.equal('listeningPhotos' in sparse.status.preview.counts, false)
}

async function testWorkbenchNormalizationAddsContinuationActions() {
  const clue = wb.normalizeBackupWorkbenchStatus(workbenchRaw())
  assert.equal(clue.actions.verifyRemote.available, true)
  assert.equal(clue.actions.verifyRemote.binding, 'verifyBinding_12345678')
  assert.equal(clue.actions.continueWork.available, false)

  const successor = wb.normalizeBackupWorkbenchStatus(successorRaw())
  assert.equal(successor.actions.continueWork.available, true)
  assert.equal(successor.actions.continueWork.binding, 'continueBinding_12345678')
  assert.equal(successor.actions.verifyRemote.available, false)
  assert.equal(successor.lastCheckState, 'blocked')
  assert.equal(successor.lastCheckResult, 'needs_wd3')
  assert.match(successor.lastCheckResultText, /已核实.*可接续/)
  assert.equal(successor.lastCheckResultText.includes('检查受阻'), false)
  assert.equal(
    wb.workbenchCheckResultText('blocked', 'needs_wd3', 'UNIQUE_SUCCESSOR'),
    successor.lastCheckResultText,
  )
  assert.equal(
    wb.workbenchCheckResultText('blocked', 'needs_wd3', 'TRUNCATED_OVER_200'),
    '检查受阻，需处理后核对',
  )
  assert.equal(
    wb.workbenchCheckResultText('blocked', 'blocked'),
    '检查受阻，需处理后核对',
  )

  const malformed = wb.normalizeBackupWorkbenchStatus(
    workbenchRaw({
      actions: {
        manual_check: { available: true },
        verify_remote: { available: true, binding: 'bad token' },
        continue_work: { available: true, binding: null },
      },
    }),
  )
  assert.equal(malformed.actions.verifyRemote.available, false)
  assert.equal(malformed.actions.continueWork.available, false)

  const old = wb.normalizeBackupWorkbenchStatus(
    workbenchRaw({
      actions: { manual_check: { available: true } },
    }),
  )
  assert.equal(old.actions.verifyRemote.available, false)
  assert.equal(old.actions.continueWork.available, false)
  assert.equal(JSON.stringify(old).includes('RAW_SENTINEL'), false)
}

async function testControllerVerifyContinueAndReleases() {
  let status = workbenchRaw()
  const verifyGate = deferred()
  const continueGate = deferred()
  const calls = []
  const host = {
    getBackupWorkbenchStatus: async () => status,
    setBackupWorkbenchUnsavedInput: async (payload) => ({
      ok: true,
      accepted: true,
      unsaved_input: payload.unsavedInput,
      seq: payload.seq,
    }),
    startBackupWorkbenchCheck: async () => ({ ok: true, accepted: true }),
    confirmBackupWorkbenchTargetConsent: async () => ({ ok: true, consented: true }),
    confirmBackupWorkbenchEmptyTargetRoot: async () => ({ ok: true, empty_root_confirmed: true }),
    verifyBackupWorkbenchRemote: async (input) => {
      calls.push(['verify', input])
      return await verifyGate.promise
    },
    startBackupWorkbenchContinuation: async (input) => {
      calls.push(['continue', input])
      return await continueGate.promise
    },
  }
  const controller = wb.createBackupWorkbenchController({ host })
  controller.setPage('ticket-page-1', 1)
  await controller.refresh()
  await flush()
  assert.equal(controller.getState().view.actions.verifyRemote.available, true)

  const firstVerify = controller.verifyRemote('verifyBinding_12345678', 'secret-password')
  await flush()
  assert.equal(controller.getState().busyAction, 'verify')
  await controller.verifyRemote('verifyBinding_12345678', 'secret-password')
  assert.equal(calls.filter((c) => c[0] === 'verify').length, 1)
  status = workbenchRaw({
    actions: {
      manual_check: { available: true },
      verify_remote: { available: true, binding: 'verifySecond_12345678' },
    },
  })
  verifyGate.resolve({
    ok: true,
    verified: false,
    state: 'password_required',
    password_required: true,
  })
  const firstResult = await firstVerify
  assert.equal(firstResult.ok, true)
  assert.equal(firstResult.passwordRequired, true)
  assert.equal(controller.getState().busyAction, null)
  assert.match(controller.getState().actionNotice, /已加密/)
  assert.match(controller.getState().actionNotice, /密码/)
  assert.equal(JSON.stringify(controller.getState()).includes('secret-password'), false)

  // Wrong binding never reaches host and does not retain busy state.
  await controller.verifyRemote('verifyBinding_12345678', 'secret-password')
  assert.equal(calls.filter((c) => c[0] === 'verify').length, 1)
  assert.match(controller.getState().actionError, /失效|刷新/)

  const rightGate = deferred()
  host.verifyBackupWorkbenchRemote = async (input) => {
    calls.push(['verify-right', input])
    return await rightGate.promise
  }
  const rightVerify = controller.verifyRemote('verifySecond_12345678', 'right-password')
  await flush()
  status = successorRaw()
  rightGate.resolve({
    ok: true,
    verified: true,
    state: 'successor',
    password_required: false,
  })
  await rightVerify
  assert.equal(controller.getState().view.mainStatus, 'remote_successor')
  assert.equal(controller.getState().view.actions.continueWork.available, true)
  assert.equal(JSON.stringify(controller.getState()).includes('right-password'), false)

  // Unsaved input blocks continuation without calling the host.
  controller.setUnsavedInput(true)
  await flush()
  const blocked = await controller.continueWork('continueBinding_12345678')
  assert.equal(blocked.ok, false)
  assert.equal(calls.some((c) => c[0] === 'continue'), false)
  assert.match(controller.getState().actionError, /未保存/)
  controller.setUnsavedInput(false)
  await flush()

  // A double click sends one continuation request; success gives the ref.
  const continueResult = controller.continueWork('continueBinding_12345678')
  await flush()
  await controller.continueWork('continueBinding_12345678')
  assert.equal(calls.filter((c) => c[0] === 'continue').length, 1)
  assert.equal(controller.getState().busyAction, 'continue')
  continueGate.resolve({
    ok: true,
    ref: { requestId: 'wd5-continue-opaque', operationId: 'op-cont-1', generation: 7 },
  })
  const result = await continueResult
  assert.equal(result.ok, true)
  assert.deepEqual(result.ref, {
    requestId: 'wd5-continue-opaque',
    operationId: 'op-cont-1',
    generation: 7,
  })
  assert.equal(controller.getState().busyAction, null)
  assert.deepEqual(calls.find((c) => c[0] === 'continue')[1], {
    binding: 'continueBinding_12345678',
  })

  // Host failures release the action and never expose raw host text.
  status = successorRaw()
  await controller.refresh({ force: true })
  host.startBackupWorkbenchContinuation = async () => {
    throw new Error('RAW_SENTINEL_HOST_TEXT')
  }
  const failed = await controller.continueWork('continueBinding_12345678')
  assert.equal(failed.ok, false)
  assert.equal(controller.getState().busyAction, null)
  assert.equal(JSON.stringify(controller.getState()).includes('RAW_SENTINEL'), false)
  assert.ok(controller.getState().actionError.length > 0)

  // Page/status invalidation makes a late action reply inert.
  status = workbenchRaw()
  await controller.refresh({ force: true })
  const lateGate = deferred()
  host.verifyBackupWorkbenchRemote = async () => await lateGate.promise
  const late = controller.verifyRemote('verifyBinding_12345678')
  await flush()
  controller.setPage('ticket-page-2', 2)
  status = workbenchRaw()
  await controller.refresh()
  lateGate.resolve({
    ok: true,
    verified: true,
    state: 'successor',
    password_required: false,
  })
  await late
  assert.equal(controller.getState().actionNotice, '')
  assert.equal(controller.getState().busyAction, null)

  // Old hosts without the two methods stay on the manual path with a fixed error.
  const oldHost = {
    getBackupWorkbenchStatus: async () => workbenchRaw(),
    setBackupWorkbenchUnsavedInput: async () => ({ ok: true, accepted: true }),
    startBackupWorkbenchCheck: async () => ({ ok: true }),
    confirmBackupWorkbenchTargetConsent: async () => ({ ok: true }),
    confirmBackupWorkbenchEmptyTargetRoot: async () => ({ ok: true }),
  }
  const oldController = wb.createBackupWorkbenchController({ host: oldHost })
  oldController.setPage('ticket-old', 1)
  await oldController.refresh()
  await flush()
  const oldVerifyResult = await oldController.verifyRemote('verifyBinding_12345678')
  assert.equal(oldVerifyResult.ok, false)
  assert.match(oldController.getState().actionError, /不支持|刷新/)
  const oldContinueResult = await oldController.continueWork('verifyBinding_12345678')
  assert.equal(oldContinueResult.ok, false)
  assert.equal(oldController.getState().busyAction, null)
}

async function testWorkbenchComponentVerifyPasswordAndContinue() {
  const source = fs.readFileSync(componentFile, 'utf8')
  const { descriptor } = parse(source, { filename: componentFile })
  assert.ok(descriptor.template)
  const script = compileScript(descriptor, { id: 'BackupWorkbenchStatus.vue' })
  const template = compileTemplate({
    source: descriptor.template.content,
    filename: componentFile,
    id: 'BackupWorkbenchStatus.vue',
    compilerOptions: {
      mode: 'function',
      bindingMetadata: script.bindings,
      isTS: true,
      expressionPlugins: ['typescript'],
    },
  })
  assert.equal(template.errors.length, 0, String(template.errors))
  const js = ts.transpileModule(script.content, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      esModuleInterop: true,
    },
    fileName: componentFile,
  }).outputText
  const unmountHooks = []
  const module = { exports: {} }
  let active = null
  const documentStub = {
    get activeElement() {
      return active
    },
  }
  vm.runInNewContext(
    js,
    {
      module,
      exports: module.exports,
      require: (spec) => {
        if (spec === 'vue') {
          return {
            ...vue,
            onBeforeUnmount(fn) {
              unmountHooks.push(fn)
            },
          }
        }
        if (spec === '../backupWorkbench') return wb
        throw new Error(`unexpected import ${spec}`)
      },
      console,
      Date,
      JSON,
      Math,
      Number,
      Promise,
      Set,
      setTimeout,
      clearTimeout,
      document: documentStub,
      nextTick: vue.nextTick,
      crypto: { randomUUID: () => 'component-test' },
    },
    { filename: componentFile },
  )
  const component = module.exports.default
  const emitted = []
  const props = vue.reactive({
    view: wb.normalizeBackupWorkbenchStatus(workbenchRaw()),
    loading: false,
    readFailed: false,
    unsavedInput: false,
    compact: false,
    frozen: false,
    panelLocked: false,
    panelLockedReason: '',
    busyAction: null,
    actionNotice: '',
    actionError: '',
  })
  const state = component.setup(props, {
    expose() {},
    emit: (...args) => emitted.push(args),
  })
  assert.equal(state.showVerifyRemoteAction.value, true)
  assert.equal(state.showContinueWorkAction.value, false)
  const trigger = {
    isConnected: true,
    focusCount: 0,
    focus() {
      this.focusCount += 1
      active = this
    },
  }
  const fakeSubmit = {
    disabled: false,
    focusCount: 0,
    focus() {
      this.focusCount += 1
      active = this
    },
  }
  const fakeCancel = {
    disabled: false,
    focusCount: 0,
    focus() {
      this.focusCount += 1
      active = this
    },
  }
  state.confirmSubmitButton.value = fakeSubmit
  state.confirmCancelButton.value = fakeCancel
  active = trigger
  emitted.length = 0
  state.onVerifyRemote()
  assert.deepEqual(emitted.at(-1), ['hold-refresh', true])
  assert.equal(state.confirmAction.value, 'verify_remote')
  assert.equal(state.pendingBinding.value, 'verifyBinding_12345678')
  await vue.nextTick()
  assert.equal(state.confirmCancelButton.value, active, 'verify dialog starts on cancel safely')
  state.verifyPassword.value = 'temporary-workbench-secret'
  emitted.length = 0
  state.submitConfirm()
  assert.deepEqual(emitted.at(-1), [
    'verify-remote',
    'verifyBinding_12345678',
    'temporary-workbench-secret',
  ])
  assert.equal(state.verifyPassword.value, '')
  assert.equal(emitted.some((args) => args.includes('temporary-workbench-secret')), true)
  assert.deepEqual(emitted.at(-2), ['hold-refresh', false])

  // Empty password sends null; closing/canceling clears the transient field.
  state.onVerifyRemote()
  await vue.nextTick()
  state.verifyPassword.value = 'cancel-secret'
  state.closeConfirm({ restoreFocus: true })
  assert.equal(state.verifyPassword.value, '')
  state.onVerifyRemote()
  await vue.nextTick()
  emitted.length = 0
  state.submitConfirm()
  assert.deepEqual(emitted.at(-1), ['verify-remote', 'verifyBinding_12345678', null])

  // Successor action is reachable and disabled by unsaved input.
  props.view = wb.normalizeBackupWorkbenchStatus(
    successorRaw({ has_unsaved_input: true }),
  )
  props.unsavedInput = true
  await vue.nextTick()
  assert.equal(state.showVerifyRemoteAction.value, false)
  assert.equal(state.showContinueWorkAction.value, true)
  assert.equal(state.continueWorkDisabled.value, true)
  assert.match(state.continueWorkDisabledReason.value, /未保存/)
  emitted.length = 0
  state.onContinueWork()
  assert.equal(emitted.length, 0)
  props.unsavedInput = false
  props.view = wb.normalizeBackupWorkbenchStatus(successorRaw())
  await vue.nextTick()
  assert.equal(state.continueWorkDisabled.value, false)
  state.onContinueWork()
  assert.deepEqual(emitted.at(-1), ['continue-work', 'continueBinding_12345678'])

  // Scope change closes a pending verify dialog and clears the password.
  props.view = wb.normalizeBackupWorkbenchStatus(workbenchRaw())
  await vue.nextTick()
  state.onVerifyRemote()
  await vue.nextTick()
  state.verifyPassword.value = 'stale-secret'
  emitted.length = 0
  props.view = wb.normalizeBackupWorkbenchStatus(
    workbenchRaw({
      scope_code: 'scope_fedcba9876543210fedcba98',
      actions: {
        manual_check: { available: true },
        verify_remote: { available: true, binding: 'verifyOther_12345678' },
      },
    }),
  )
  await vue.nextTick()
  assert.equal(state.confirmAction.value, null)
  assert.equal(state.verifyPassword.value, '')
  assert.deepEqual(emitted.at(-1), ['hold-refresh', false])

  for (const marker of [
    'backup-workbench-verify-remote',
    'backup-workbench-continue',
    'backup-workbench-verify-password',
    'backup-workbench-verify-hint',
    '接续工作',
    '核对来源',
    '远端备份若已加密',
    '下载远端原件',
    '网络流量',
    '不会自动切换',
    '不会自动上传',
    'focus-visible',
    'overflow-wrap: anywhere',
    'white-space: normal',
  ]) {
    assert.ok(source.includes(marker), `missing component marker ${marker}`)
  }
  assert.equal(/不会[^<]{0,24}下载完整备份/.test(source), false)
  // Both compact (home) and detail templates expose the bounded actions.
  const compactStart = source.indexOf('v-if="compact"')
  const detailStart = source.indexOf('<template v-else>')
  const compactBlock = source.slice(compactStart, detailStart)
  assert.match(compactBlock, /backup-workbench-verify-remote|backup-workbench-continue/)
  assert.match(source, /@click="onContinueWork"/)
  assert.match(source, /@click="onVerifyRemote"/)
  assert.equal(source.includes('v-html'), false)
  assert.equal(source.includes('RAW_SENTINEL'), false)
  for (const hook of unmountHooks) hook()
}

function resolveTsFile(spec, fromFile) {
  const base = path.resolve(path.dirname(fromFile), spec)
  for (const candidate of [base, `${base}.ts`, path.join(base, 'index.ts')]) {
    if (fs.existsSync(candidate) && fs.statSync(candidate).isFile()) return candidate
  }
  return null
}

class PanelHarness {
  constructor() {
    this.moduleCache = new Map()
    this.unmounts = []
    this.uuidSeq = 0
    this.emitted = []
  }
  _sandbox(module) {
    const harness = this
    return {
      module,
      exports: module.exports,
      require: (spec) => this._require(spec, harness._currentFile),
      console,
      Date,
      JSON,
      Math,
      Number,
      Promise,
      Set,
      setTimeout,
      clearTimeout,
      crypto: { randomUUID: () => `req-${++harness.uuidSeq}` },
    }
  }
  _require(spec, fromFile) {
    if (spec === 'vue') {
      return { ...vue, onBeforeUnmount: (fn) => this.unmounts.push(fn) }
    }
    if (spec.endsWith('.vue')) return {}
    const file = resolveTsFile(spec, fromFile)
    if (!file) throw new Error(`cannot resolve ${spec} from ${fromFile}`)
    if (this.moduleCache.has(file)) return this.moduleCache.get(file)
    const js = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2022,
        esModuleInterop: true,
      },
    }).outputText
    const module = { exports: {} }
    const previous = this._currentFile
    this._currentFile = file
    try {
      vm.runInNewContext(js, this._sandbox(module), { filename: file })
    } finally {
      this._currentFile = previous
    }
    this.moduleCache.set(file, module.exports)
    return module.exports
  }
  mount(props = {}) {
    const source = fs.readFileSync(panelFile, 'utf8')
    const { descriptor } = parse(source, { filename: panelFile })
    const compiled = compileScript(descriptor, { id: 'BackupRestorePanel.vue' }).content
    const js = ts.transpileModule(compiled, {
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2022,
        esModuleInterop: true,
      },
    }).outputText
    const module = { exports: {} }
    const previous = this._currentFile
    this._currentFile = panelFile
    try {
      vm.runInNewContext(js, this._sandbox(module), { filename: panelFile })
    } finally {
      this._currentFile = previous
    }
    const component = module.exports.default
    const reactiveProps = vue.reactive({
      open: true,
      mode: 'settings',
      host: null,
      frozen: false,
      ...props,
    })
    const state = component.setup(reactiveProps, {
      expose() {},
      emit: (...args) => this.emitted.push(args),
    })
    return {
      state,
      props: reactiveProps,
      emitted: this.emitted,
      unmount: () => {
        for (const hook of this.unmounts) hook()
      },
    }
  }
  events(name) {
    return this.emitted.filter(([event]) => event === name).map(([, value]) => value)
  }
}

function panelStatus(overrides = {}) {
  return {
    requestId: 'req-1',
    operationId: 'op-restore',
    generation: 1,
    kind: 'restore',
    phase: 'verifying',
    ...overrides,
  }
}

function panelPreview(overrides = {}) {
  return {
    displayName: 'backup.kgmbackup',
    createdAt: '2027-01-02T12:00:00Z',
    appVersion: '1.0.3',
    formatVersion: 1,
    dbRevision: '0032',
    confirmationToken: 'confirm-token',
    profileLabel: '王老师',
    classLabel: '中一班',
    termLabel: '秋季学期',
    counts: {
      plans: 1,
      observations: 2,
      photos: 3,
      listeningRecords: 4,
      listeningPhotos: 5,
      others: 0,
    },
    profilePresent: true,
    credentialAvailability: 'needs_reentry',
    credentialPortable: false,
    warnings: ['legacy_schema_migrated', 'RAW_SENTINEL_WARNING'],
    ...overrides,
  }
}

function makePanelHost(overrides = {}) {
  const calls = []
  const webdavCalls = []
  let currentStatus = null
  const host = {
    getStartupMaintenanceState: async () => ({ state: 'ready' }),
    chooseRestoreSource: async () => ({
      ok: true,
      selection: {
        selectionId: 'selection-1',
        displayName: 'backup.kgmbackup',
        encrypted: true,
      },
    }),
    startRestoreVerify: async (input) => {
      calls.push({ name: 'startRestoreVerify', input })
      return { requestId: input.requestId, operationId: 'op-restore', generation: 1 }
    },
    confirmRestore: async (input) => {
      calls.push({ name: 'confirmRestore', input })
      return { requestId: input.requestId, operationId: input.operationId, generation: input.generation + 1 }
    },
    queryMaintenance: async (ref) => {
      calls.push({ name: 'queryMaintenance', ref })
      return currentStatus ? { state: 'found', status: currentStatus } : { state: 'unknown' }
    },
    cancelMaintenance: async (ref) => {
      calls.push({ name: 'cancelMaintenance', ref })
      return { accepted: true, state: 'cancelled' }
    },
    getWebdavConfig: async () => ({
      available: true,
      config: {
        configured: true,
        url: 'https://dav.example/backup/',
        username: 'teacher',
        passwordAvailable: true,
      },
    }),
    saveWebdavConfig: async (input) => {
      webdavCalls.push({ name: 'saveWebdavConfig', input })
      return {
        ok: true,
        config: {
          configured: true,
          url: input.url,
          username: input.username,
          passwordAvailable: true,
        },
      }
    },
    listWebdavVersions: async () => {
      webdavCalls.push({ name: 'listWebdavVersions' })
      return { versions: [], endpointFingerprint: 'fp-1' }
    },
    startWebdavBackup: async (input) => {
      webdavCalls.push({ name: 'startWebdavBackup', input })
      return { requestId: input.requestId, operationId: 'webdav-backup-op', generation: 1 }
    },
    startWebdavDownload: async (input) => {
      webdavCalls.push({ name: 'startWebdavDownload', input })
      return { requestId: input.requestId, operationId: 'download-op', generation: 1 }
    },
    releaseWebdavSelection: async (selectionId) => {
      webdavCalls.push({ name: 'releaseWebdavSelection', selectionId })
      return { released: true }
    },
    ...overrides,
  }
  return {
    host,
    calls,
    webdavCalls,
    setStatus: (value) => {
      currentStatus = value
    },
  }
}

async function testPanelContinuationPreviewAndConfirm() {
  const fake = makePanelHost()
  const harness = new PanelHarness()
  const mounted = harness.mount({
    host: fake.host,
    view: 'webdav-restore',
    initialOperationRef: {
      requestId: 'wd5-continue-opaque',
      operationId: 'op-cont-1',
      generation: 7,
    },
    currentArchiveLabel: '当前合成档案 · 中一班',
    workbenchView: wb.normalizeBackupWorkbenchStatus(successorRaw()),
  })
  await flush()
  await flush()
  const { state, props, emitted } = mounted
  assert.equal(state.phase.value, 'downloading')
  assert.equal(state.operation.value?.operationId, 'op-cont-1')
  assert.equal(fake.webdavCalls.some((c) => c.name === 'listWebdavVersions'), false)
  assert.equal(fake.webdavCalls.some((c) => c.name === 'startWebdavDownload'), false)
  assert.ok(emitted.some(([name]) => name === 'continuation-consumed'))
  assert.equal(state.operationLabel.value.includes('接续') || state.previewSourceText.value.length > 0, true)

  fake.setStatus(
    panelStatus({
      requestId: 'wd5-continue-opaque',
      operationId: 'op-cont-1',
      generation: 7,
      phase: 'downloaded',
      selection: {
        selectionId: 'webdav-sel-cont',
        displayName: 'backup.kgmbackup',
        encrypted: true,
      },
    }),
  )
  await state.refreshStatus()
  assert.equal(state.phase.value, 'password')
  assert.equal(state.selection.value?.selectionId, 'webdav-sel-cont')
  assert.equal(state.webdavSelectionId.value, 'webdav-sel-cont')
  assert.equal(fake.calls.some((c) => c.name === 'confirmRestore'), false)

  state.password.value = 'temporary-restore-secret'
  const verifyPromise = state.startRestoreVerify()
  assert.equal(state.password.value, '', 'restore password cleared before await')
  await verifyPromise
  await flush()
  const verifyCall = fake.calls.filter((c) => c.name === 'startRestoreVerify').at(-1)
  assert.equal(verifyCall.input.password, 'temporary-restore-secret')
  assert.equal(verifyCall.input.selectionId, 'webdav-sel-cont')
  assert.equal('request_id' in verifyCall.input, false)
  assert.equal(state.password.value, '')

  fake.setStatus(
    panelStatus({
      requestId: verifyCall.input.requestId,
      operationId: 'op-restore',
      generation: 1,
      phase: 'preview',
      preview: panelPreview(),
    }),
  )
  await state.refreshStatus()
  assert.equal(state.phase.value, 'preview')
  assert.match(state.previewSourceText.value, /来源/)
  assert.match(state.previewSourceText.value, /可信唯一后继|另一台电脑/)
  assert.match(state.previewDisplayCreatedAt.value, /2027/)
  assert.equal(state.previewCountString('photos'), '3')
  assert.equal(state.previewPhotoTotal.value, 8)
  assert.equal(state.previewCountString('others'), '0')
  assert.equal(state.countLabel(undefined), '待核对')
  assert.ok(state.previewWarningLines.value.some((line) => /旧版/.test(line)))
  assert.equal(state.previewWarningLines.value.some((line) => line.includes('RAW_SENTINEL')), false)
  assert.match(state.previewDiffText.value, /逐项差异待核对/)
  assert.equal(state.previewDiffText.value.includes('未提供'), false)
  assert.equal(state.previewDiffText.value.includes('可能变化'), false)
  assert.equal(state.previewDiffText.value.includes('无变化'), false)
  assert.match(
    state.previewClassroomText.value,
    /此版本暂未接入班务，旧包不含班务资料/,
  )
  assert.equal(state.previewClassroomText.value.includes('班务页'), false)
  assert.equal(state.previewClassroomText.value.includes('待核对'), false)
  assert.match(state.currentArchiveText.value, /当前合成档案/)
  assert.match(state.credentialLabel.value, /重新填写|需要/)
  assert.equal(state.canConfirmPreview.value, false)
  state.confirmChecked.value = true
  assert.equal(state.canConfirmPreview.value, true)
  props.workbenchUnsavedInput = true
  await vue.nextTick()
  assert.equal(state.canConfirmPreview.value, false)
  props.workbenchUnsavedInput = false
  await vue.nextTick()
  assert.equal(state.canConfirmPreview.value, true)
  assert.match(state.confirmButtonText.value, /确认恢复这份备份/)
  assert.match(state.confirmBoundaryText.value, /整组/)
  assert.match(state.confirmBoundaryText.value, /保护/)
  assert.match(state.confirmBoundaryText.value, /不可取消|不能取消/)

  const confirmPromise = state.confirmRestoreAction()
  assert.equal(state.phase.value, 'waiting')
  await state.confirmRestoreAction()
  assert.equal(
    fake.calls.filter((c) => c.name === 'confirmRestore').length,
    1,
    'double confirmation sends one request',
  )
  await confirmPromise
  await flush()
  const confirmCall = fake.calls.find((c) => c.name === 'confirmRestore')
  assert.equal(confirmCall.input.confirmationToken, 'confirm-token')
  assert.equal(Object.keys(confirmCall.input).sort().join(','), 'confirmationToken,generation,operationId,requestId')

  fake.setStatus(
    panelStatus({
      requestId: confirmCall.input.requestId,
      operationId: confirmCall.input.operationId,
      generation: confirmCall.input.generation + 1,
      phase: 'error',
      protection: { displayText: '恢复前保护副本：合成保护包。自动保留，不会自动删除。' },
      error: {
        code: 'CONTINUITY_COMMIT_PENDING',
        message: 'RAW_SENTINEL_REOPEN_TEXT',
        committed: true,
        nextAction: 'restart_app',
      },
    }),
  )
  await state.refreshStatus()
  assert.equal(state.phase.value, 'error')
  assert.equal(state.errorTextValue.value, '资料已恢复，接续状态待核对')
  assert.match(state.errorDescriptionValue.value, /已恢复/)
  assert.match(state.errorDescriptionValue.value, /待核对/)
  assert.match(state.errorDescriptionValue.value, /不会自动重装|不会自动重新安装/)
  assert.match(state.errorDescriptionValue.value, /不会自动上传/)
  assert.equal(state.errorDescriptionValue.value.includes('RAW_SENTINEL'), false)
  assert.equal(state.restoreOutcome.value, 'restored_pending')
  assert.match(state.protection.value?.displayText ?? '', /保护副本/)
  assert.equal(emitted.some(([name]) => name === 'completed'), false)
  mounted.unmount()
}

async function testPanelWrongPasswordRetryLateAndCancelRelease() {
  const fake = makePanelHost()
  const harness = new PanelHarness()
  const mounted = harness.mount({
    host: fake.host,
    view: 'webdav-restore',
  })
  await flush()
  const { state, unmount } = mounted
  state.selection.value = {
    selectionId: 'webdav-sel-1',
    displayName: 'backup.kgmbackup',
    encrypted: true,
  }
  state.webdavSelectionId.value = 'webdav-sel-1'
  state.kind.value = 'restore'
  state.phase.value = 'password'

  state.password.value = 'wrong-secret'
  const first = state.startRestoreVerify()
  assert.equal(state.password.value, '')
  await first
  await flush()
  const start1 = fake.calls.filter((c) => c.name === 'startRestoreVerify').at(-1)
  fake.setStatus(
    panelStatus({
      requestId: start1.input.requestId,
      operationId: 'op-restore',
      generation: 1,
      phase: 'password',
      error: {
        code: 'WRONG_PASSWORD',
        message: '密码不正确，请重新输入',
        committed: false,
        nextAction: 'retry_password',
      },
    }),
  )
  await state.refreshStatus()
  assert.equal(state.phase.value, 'password')
  assert.equal(state.selection.value?.selectionId, 'webdav-sel-1')
  assert.equal(state.webdavSelectionId.value, 'webdav-sel-1')
  assert.equal(state.password.value, '')
  assert.equal(fake.webdavCalls.some((c) => c.name === 'releaseWebdavSelection'), false)

  state.password.value = 'right-secret'
  const second = state.startRestoreVerify()
  assert.equal(state.password.value, '')
  await second
  await flush()
  const start2 = fake.calls.filter((c) => c.name === 'startRestoreVerify').at(-1)
  assert.equal(start2.input.selectionId, 'webdav-sel-1')
  assert.notEqual(start2.input.requestId, start1.input.requestId)
  assert.equal(state.password.value, '')
  assert.equal(state.selection.value?.selectionId, 'webdav-sel-1')

  // A late answer for the retired request/operation cannot replace the new one.
  fake.setStatus(
    panelStatus({
      requestId: start1.input.requestId,
      operationId: 'op-old',
      generation: 1,
      phase: 'error',
      error: { code: 'RESTORE_FAILED', message: '旧应答', committed: false, nextAction: 'retry' },
    }),
  )
  await state.refreshStatus()
  assert.notEqual(state.phase.value, 'error')
  assert.equal(state.phase.value, 'verifying')

  // Cancelling a handed-off verify selection releases staging and clears password.
  fake.setStatus(
    panelStatus({
      requestId: start2.input.requestId,
      operationId: 'op-restore',
      generation: 1,
      phase: 'verifying',
    }),
  )
  await state.refreshStatus()
  assert.equal(state.webdavSelectionId.value, 'webdav-sel-1', 'selection id retained before cancel')
  assert.equal(state.cancelButtonDisabled.value, false)
  state.phase.value = 'switching'
  assert.equal(state.cancelButtonDisabled.value, true)
  state.phase.value = 'reopening'
  assert.equal(state.cancelButtonDisabled.value, true)
  state.phase.value = 'verifying'
  assert.equal(state.cancelButtonDisabled.value, false)
  state.password.value = 'should-clear'
  await state.cancel()
  assert.equal(state.phase.value, 'cancelled')
  assert.equal(state.password.value, '')
  assert.equal(state.preview.value, null)
  assert.equal(state.selection.value, null)
  assert.equal(
    fake.webdavCalls.filter((c) => c.name === 'releaseWebdavSelection').at(-1)?.selectionId,
    'webdav-sel-1',
  )
  unmount()
}

async function testPanelPreviewMissingValuesAndScopeInvalidation() {
  const fake = makePanelHost()
  const harness = new PanelHarness()
  const mounted = harness.mount({
    host: fake.host,
    view: 'local-restore',
    currentArchiveLabel: '',
    workbenchView: wb.normalizeBackupWorkbenchStatus(
      workbenchRaw({ scope_code: 'scope_0123456789abcdef01234567' }),
    ),
  })
  await flush()
  const { state, props, unmount } = mounted
  state.kind.value = 'restore'
  state.phase.value = 'preview'
  state.preview.value = panelPreview({
    counts: { plans: 1 },
    profileLabel: undefined,
    classLabel: undefined,
    termLabel: undefined,
    profilePresent: true,
    warnings: [],
    createdAt: '',
  })
  assert.equal(state.previewCountString('plans'), '1')
  assert.equal(state.previewCountString('observations'), '待核对')
  assert.equal(state.previewCountString('photos'), '待核对')
  assert.equal(state.previewCountString('listeningRecords'), '待核对')
  assert.equal(state.previewCountString('listeningPhotos'), '待核对')
  assert.equal(state.previewCountString('others'), '待核对')
  assert.equal(state.previewPhotoTotal.value, null)
  assert.equal(state.previewDisplayCreatedAt.value, '待核对')
  assert.match(state.previewScopeText.value, /待核对/)
  assert.doesNotMatch(state.previewScopeText.value, /0/)
  assert.match(state.previewDiffText.value, /逐项差异待核对/)
  assert.match(
    state.previewClassroomText.value,
    /此版本暂未接入班务，旧包不含班务资料/,
  )
  assert.equal(state.previewClassroomText.value.includes('班务页'), false)
  assert.match(state.currentArchiveText.value, /待核对|当前档案/)

  state.confirmChecked.value = true
  state.operation.value = { requestId: 'v', operationId: 'op-restore', generation: 1 }
  state.preview.value = panelPreview()
  assert.equal(state.canConfirmPreview.value, true)
  props.workbenchView = wb.normalizeBackupWorkbenchStatus(
    workbenchRaw({ scope_code: 'scope_fedcba9876543210fedcba98' }),
  )
  await vue.nextTick()
  assert.equal(state.preview.value, null)
  assert.equal(state.confirmChecked.value, false)
  assert.equal(state.phase.value, 'error')
  assert.equal(state.error.value?.code, 'CONTINUITY_SCOPE_CHANGED')
  assert.equal(state.canConfirmPreview.value, false)
  unmount()
}

async function testPanelCompletionOutcomesAndOldHostManual() {
  const fake = makePanelHost()
  const harness = new PanelHarness()
  const mounted = harness.mount({ host: fake.host, view: 'local-restore' })
  await flush()
  const { state, unmount } = mounted
  state.kind.value = 'restore'
  state.selection.value = {
    selectionId: 'selection-1',
    displayName: 'backup.kgmbackup',
    encrypted: false,
  }
  state.phase.value = 'preview'
  state.preview.value = panelPreview()
  state.confirmChecked.value = true
  state.operation.value = { requestId: 'v', operationId: 'op-restore', generation: 1 }
  await state.confirmRestoreAction()
  const confirm = fake.calls.find((c) => c.name === 'confirmRestore')
  fake.setStatus(
    panelStatus({
      requestId: confirm.input.requestId,
      operationId: confirm.input.operationId,
      generation: confirm.input.generation + 1,
      phase: 'completed',
      reopened: true,
      warnings: ['ai_key_reseal_failed', 'continuity_state_pending'],
    }),
  )
  await state.refreshStatus()
  assert.equal(state.phase.value, 'completed')
  assert.equal(state.restoreOutcome.value, 'restored_pending')
  assert.match(state.restoreCompletionTitle.value, /已恢复.*待核对/)
  assert.match(state.completionWarning.value, /接续状态待核对|以当前备份状态/)
  assert.match(state.restoreCompletionSubtitle.value, /不会自动上传|不会自动重装/)
  assert.equal(state.completionWarning.value.includes('RAW_'), false)
  const pendingRecovered = mounted.emitted.filter(([name]) => name === 'recovered')
  assert.equal(pendingRecovered.length, 1)
  assert.equal(pendingRecovered[0][1], true)
  unmount()
  harness.emitted.length = 0

  const fakeSuccess = makePanelHost()
  const successMounted = harness.mount({ host: fakeSuccess.host, view: 'local-restore' })
  await flush()
  const successState = successMounted.state
  successState.kind.value = 'restore'
  successState.phase.value = 'preview'
  successState.preview.value = panelPreview()
  successState.confirmChecked.value = true
  successState.operation.value = { requestId: 'v', operationId: 'op-restore', generation: 1 }
  await successState.confirmRestoreAction()
  const successConfirm = fakeSuccess.calls.find((c) => c.name === 'confirmRestore')
  fakeSuccess.setStatus(
    panelStatus({
      requestId: successConfirm.input.requestId,
      operationId: successConfirm.input.operationId,
      generation: successConfirm.input.generation + 1,
      phase: 'completed',
      reopened: true,
    }),
  )
  await successState.refreshStatus()
  assert.equal(successState.phase.value, 'completed')
  assert.equal(successState.restoreOutcome.value, 'restored')
  assert.equal(successState.restoreCompletionTitle.value, '已从所选版本恢复')
  const normalRecovered = successMounted.emitted.filter(([name]) => name === 'recovered')
  assert.equal(normalRecovered.length, 1)
  assert.equal(normalRecovered[0][1], false)
  successMounted.unmount()
  harness.emitted.length = 0

  const fake2 = makePanelHost()
  const mounted2 = harness.mount({ host: fake2.host, view: 'local-restore' })
  await flush()
  const s2 = mounted2.state
  s2.kind.value = 'restore'
  s2.phase.value = 'preview'
  s2.preview.value = panelPreview()
  s2.confirmChecked.value = true
  s2.operation.value = { requestId: 'v', operationId: 'op-restore', generation: 1 }
  await s2.confirmRestoreAction()
  const c2 = fake2.calls.find((c) => c.name === 'confirmRestore')
  fake2.setStatus(
    panelStatus({
      requestId: c2.input.requestId,
      operationId: c2.input.operationId,
      generation: c2.input.generation + 1,
      phase: 'error',
      error: {
        code: 'REOPEN_FAILED',
        message: 'host raw detail',
        committed: true,
        nextAction: 'restart_app',
      },
    }),
  )
  await s2.refreshStatus()
  assert.equal(s2.phase.value, 'error')
  assert.equal(s2.errorTextValue.value, '资料已恢复，重新打开失败，请重启应用')
  assert.match(s2.errorDescriptionValue.value, /重新打开失败/)
  assert.match(s2.errorDescriptionValue.value, /不会自动重装|不会自动重新安装/)
  assert.match(s2.errorDescriptionValue.value, /不会自动上传/)
  assert.equal(s2.errorDescriptionValue.value.includes('host raw detail'), false)
  assert.equal(s2.restoreOutcome.value, 'reopen_failed')
  assert.equal(mounted2.emitted.filter(([name]) => name === 'recovered').length, 0)
  mounted2.unmount()
  harness.emitted.length = 0

  // Old host without workbench hooks keeps the manual restore flow.
  const oldFake = makePanelHost()
  oldFake.host.getBackupWorkbenchStatus = undefined
  const oldMounted = harness.mount({ host: oldFake.host, view: 'local-restore' })
  await flush()
  await oldMounted.state.chooseRestoreSource()
  assert.equal(oldMounted.state.phase.value, 'password')
  oldMounted.state.password.value = 'pw'
  await oldMounted.state.submitCredentials()
  const oldStart = oldFake.calls.filter((c) => c.name === 'startRestoreVerify').at(-1)
  assert.ok(oldStart)
  assert.equal(oldStart.input.selectionId, 'selection-1')
  oldMounted.unmount()
}

async function testPendingWarningsReopenTriggerOneRecoveredReloadTag() {
  for (const warnings of [
    ['receipt_archive_pending'],
    ['continuity_state_pending'],
    ['ai_key_reseal_failed', 'receipt_archive_pending'],
  ]) {
    const harness = new PanelHarness()
    const fake = makePanelHost()
    const mounted = harness.mount({ host: fake.host, view: 'local-restore' })
    await flush()
    const { state } = mounted
    state.kind.value = 'restore'
    state.phase.value = 'preview'
    state.preview.value = panelPreview()
    state.confirmChecked.value = true
    state.operation.value = { requestId: 'v', operationId: 'op-restore', generation: 1 }
    await state.confirmRestoreAction()
    const confirm = fake.calls.find((c) => c.name === 'confirmRestore')
    fake.setStatus(
      panelStatus({
        requestId: confirm.input.requestId,
        operationId: confirm.input.operationId,
        generation: confirm.input.generation + 1,
        phase: 'completed',
        reopened: true,
        protection: { displayText: '恢复前保护副本：合成保护。自动保留。' },
        warnings,
      }),
    )
    await state.refreshStatus()
    assert.equal(state.phase.value, 'completed')
    assert.equal(state.restoreOutcome.value, 'restored_pending')
    assert.equal(state.restoreCompletionTitle.value, '已恢复，接续状态待核对')
    assert.match(state.completionWarning.value, /待核对/)
    const recovered = mounted.emitted.filter(([name]) => name === 'recovered')
    assert.equal(recovered.length, 1, `one recovered event for ${warnings.join(',')}`)
    assert.equal(recovered[0][1], true, 'restricted pending marker true')
    // A repeated poll of the same terminal status must not duplicate the hand-off.
    await state.refreshStatus()
    assert.equal(
      mounted.emitted.filter(([name]) => name === 'recovered').length,
      1,
      'recovered hand-off stays single',
    )
    // Pending state is not rendered as a normal success title.
    assert.notEqual(state.restoreCompletionTitle.value, '已从所选版本恢复')
    assert.equal(JSON.stringify(mounted.emitted).includes('已从所选版本恢复'), false)
    mounted.unmount()
  }
}

async function testPanelRealErrorCodesAndCancelBoundary() {
  const fake = makePanelHost()
  const harness = new PanelHarness()
  const mounted = harness.mount({ host: fake.host, view: 'local-restore' })
  await flush()
  const { state } = mounted
  state.kind.value = 'restore'
  state.phase.value = 'error'
  state.error.value = {
    code: 'CONTINUITY_COMMIT_PENDING',
    message: 'RAW_SENTINEL_HOST_PENDING',
    committed: true,
    nextAction: 'restart_app',
  }
  assert.equal(state.errorTextValue.value, '资料已恢复，接续状态待核对')
  assert.match(state.errorDescriptionValue.value, /不会自动重装/)
  assert.match(state.errorDescriptionValue.value, /不会自动上传/)
  assert.equal(/请重新安装|请再次安装|重新上传/.test(state.errorDescriptionValue.value), false)
  assert.equal(state.errorDescriptionValue.value.includes('RAW_SENTINEL'), false)
  state.error.value = {
    code: 'REOPEN_FAILED',
    message: 'RAW_SENTINEL_HOST_REOPEN',
    committed: true,
    nextAction: 'restart_app',
  }
  assert.equal(state.errorTextValue.value, '资料已恢复，重新打开失败，请重启应用')
  assert.match(state.errorDescriptionValue.value, /重新打开失败/)
  assert.match(state.errorDescriptionValue.value, /不会自动重装/)
  assert.match(state.errorDescriptionValue.value, /不会自动上传/)
  assert.equal(/请重新安装|请再次安装|重新上传/.test(state.errorDescriptionValue.value), false)
  assert.equal(state.errorDescriptionValue.value.includes('RAW_SENTINEL'), false)
  state.phase.value = 'waiting'
  assert.equal(state.cancelButtonDisabled.value, false)
  state.phase.value = 'switching'
  assert.equal(state.cancelButtonDisabled.value, true)
  state.phase.value = 'reopening'
  assert.equal(state.cancelButtonDisabled.value, true)
  mounted.unmount()
}

async function testSourceWiringHomeDetailBridgeAndHandshake() {
  const read = (rel) => fs.readFileSync(path.join(d1Dir, rel), 'utf8')
  const app = read('App.vue')
  const home = read('views/WorkbenchHomePanel.vue')
  const view = read('views/WorkbenchView.vue')
  const panel = read('views/BackupRestorePanel.vue')
  const component = read('components/BackupWorkbenchStatus.vue')
  const bridge = read('bridge.ts')
  const workbench = read('backupWorkbench.ts')

  assert.match(bridge, /verify_backup_workbench_remote\?:/)
  assert.match(bridge, /start_backup_workbench_continuation\?:/)
  assert.match(bridge, /verifyBackupWorkbenchRemote\(input/)
  assert.match(bridge, /startBackupWorkbenchContinuation\(input/)
  assert.doesNotMatch(bridge, /start_backup_workbench_continuation\([^)]*request_id/)
  assert.match(app, /handleWorkbenchVerifyRemote/)
  assert.match(app, /handleWorkbenchContinueWork/)
  assert.match(app, /verifyBackupWorkbenchRemote:/)
  assert.match(app, /startBackupWorkbenchContinuation:/)
  assert.match(app, /continuationRef/)
  assert.match(app, /:initial-operation-ref="continuationRef"/)
  assert.match(app, /continuation-consumed/)
  assert.match(app, /@workbench-verify-remote="handleWorkbenchVerifyRemote"/)
  assert.match(app, /@workbench-continue-work="handleWorkbenchContinueWork"/)
  assert.match(home, /workbench-verify-remote/)
  assert.match(home, /workbench-continue-work/)
  assert.match(view, /workbench-verify-remote/)
  assert.match(view, /workbench-continue-work/)
  assert.match(panel, /workbench-verify-remote/)
  assert.match(panel, /workbench-continue-work/)
  assert.match(panel, /initialOperationRef/)
  assert.match(panel, /continuation-consumed/)
  assert.match(panel, /@verify-remote=/)
  assert.match(panel, /@continue-work=/)
  assert.match(component, /verify-remote/)
  assert.match(component, /continue-work/)
  assert.match(workbench, /verifyRemote/)
  assert.match(workbench, /continueWork/)
  assert.match(panel, /确认恢复这份备份/)
  assert.match(panel, /:deep\(\.el-checkbox__label\)/)
  assert.match(panel, /overflow-wrap:\s*anywhere/)
  assert.match(panel, /white-space:\s*normal/)
  assert.match(panel, /height:\s*auto/)
  assert.match(panel, /backup-preview-source/)
  assert.match(panel, /backup-preview-created/)
  assert.match(panel, /backup-preview-scope/)
  assert.match(panel, /backup-preview-counts/)
  assert.match(panel, /backup-preview-listening/)
  assert.match(panel, /backup-preview-current/)
  assert.match(panel, /backup-preview-diff/)
  assert.match(panel, /backup-preview-classroom/)
  assert.match(panel, /backup-preview-credential/)
  assert.match(panel, /backup-confirm-boundary/)
  assert.match(panel, /backup-confirm-unsaved/)
  assert.match(panel, /backup-restore-outcome/)
  assert.match(panel, /逐项差异待核对/)
  assert.match(panel, /此版本暂未接入班务，旧包不含班务资料/)
  assert.equal(panel.includes('恢复后请在班务页核对'), false)
  assert.equal(panel.includes('未提供可核对的逐项差异数据'), false)
  assert.match(panel, /cancelButtonDisabled/)
  assert.match(app, /maintenanceNotice\.value\s*=\s*'已从所选版本恢复'/)
  assert.match(app, /onMaintenanceRecovered\(\s*pending/)
  assert.match(app, /maintenanceNotice\.value\s*=\s*'已恢复，接续状态待核对'/)
  assert.equal((app.match(/@recovered="onMaintenanceRecovered"/g) ?? []).length, 2)
  assert.match(app, /await reloadContext\(\)/)
  assert.equal(/if \(pending[^)]*\)\s*return/.test(app), false)
  assert.match(app, /ElMessage\.success\('已从所选版本恢复'\)/)
  assert.match(app, /ElMessage\.warning\('已恢复，接续状态待核对'\)/)
  assert.match(panel, /el-checkbox__label/)
  assert.equal(panel.includes('v-html'), false)
  assert.equal(panel.includes('window.pywebview'), false)
  assert.equal(panel.includes('payload_base64'), false)
  assert.equal(panel.includes('save_docx'), false)
  assert.equal(panel.includes('fetch('), false)
  // Original editor/close handshake stays present and unchanged in shape.
  assert.match(app, /registerPageHandlers\(/)
  assert.match(app, /complete_close/)
  assert.match(app, /set_page_busy/)
  assert.match(app, /beforeunload|onBeforeUnmount/)
}

await check('real bridge verify/continue payloads and old-host degradation', testBridgeContinuationContract)
await check('bridge preview counts, listening photos, warnings and missing-value mapping', testBridgePreviewCountsAndWarnings)
await check('workbench normalization exposes explicit verify and continue actions', testWorkbenchNormalizationAddsContinuationActions)
await check('workbench controller verify/continue single-flight, password transient, stale and release', testControllerVerifyContinueAndReleases)
await check('workbench component verify dialog, keyboard focus, password clearing and continue disabled reasons', testWorkbenchComponentVerifyPasswordAndContinue)
await check('panel continuation attaches existing download/verify/preview and explicit confirm', testPanelContinuationPreviewAndConfirm)
await check('panel wrong-password retry, late answers and cancel release', testPanelWrongPasswordRetryLateAndCancelRelease)
await check('panel preview missing values, listening counts and scope invalidation', testPanelPreviewMissingValuesAndScopeInvalidation)
await check('panel completion outcomes, reopen failure and old-host manual fallback', testPanelCompletionOutcomesAndOldHostManual)
await check('pending warning completed+reopened triggers one recovered reload tag', testPendingWarningsReopenTriggerOneRecoveredReloadTag)
await check('panel real error codes, no reinstall guidance and switching/reopening cancel boundary', testPanelRealErrorCodesAndCancelBoundary)
await check('home/detail/App/bridge wiring keeps original handshake boundaries', testSourceWiringHomeDetailBridgeAndHandshake)

if (failures.length) {
  for (const failure of failures) {
    console.error(`\n--- ${failure.name} ---`)
    console.error(failure.err?.stack || failure.err)
  }
  console.error(`\nbackup-continuity: ${passed} passed, ${failures.length} failed`)
  process.exit(1)
}
console.log(`\nbackup-continuity: ${passed} checks passed`)
