/**
 * B2 backup/restore panel async state regressions.
 *
 * These execute the real SFC <script setup> with real Vue refs/watchers and a
 * fake typed host. They are not DOM/WebView2/native-dialog tests. No real file,
 * path, password, network or core backup/restore code is used.
 *
 * Run with:  node src/d1/d1.backup-ui.test.mjs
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

let passed = 0
function ok(name) {
  passed += 1
  console.log(`  ok - ${name}`)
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
      return {
        ...vue,
        onBeforeUnmount: (fn) => this.unmounts.push(fn),
      }
    }
    if (spec.endsWith('.vue')) return {}
    const file = resolveTsFile(spec, fromFile)
    if (!file) throw new Error(`cannot resolve ${spec} from ${fromFile}`)
    if (this.moduleCache.has(file)) return this.moduleCache.get(file)
    const source = fs.readFileSync(file, 'utf8')
    const js = ts.transpileModule(source, {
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

  mount(props) {
    const source = fs.readFileSync(panelFile, 'utf8')
    const { descriptor } = parse(source, { filename: panelFile })
    const compiled = compileScript(descriptor, {
      id: 'BackupRestorePanel.vue',
    }).content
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

function status(overrides = {}) {
  return {
    requestId: 'req-1',
    operationId: 'restore-op',
    generation: 1,
    kind: 'restore',
    phase: 'verifying',
    ...overrides,
  }
}

function continuityStatus(overrides = {}) {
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

function makeHost(overrides = {}) {
  const calls = []
  const webdavCalls = []
  let currentStatus = null
  const host = {
    getStartupMaintenanceState: async () => ({ state: 'ready' }),
    chooseBackupTarget: async () => ({
      ok: true,
      target: { targetId: 'target-1', displayName: 'backup.kgmbackup' },
    }),
    chooseRestoreSource: async () => ({
      ok: true,
      selection: {
        selectionId: 'selection-1',
        displayName: 'backup.kgmbackup',
        encrypted: true,
      },
    }),
    startBackup: async (input) => {
      calls.push({ name: 'startBackup', input })
      return { requestId: input.requestId, operationId: 'backup-op', generation: 1 }
    },
    startRestoreVerify: async (input) => {
      calls.push({ name: 'startRestoreVerify', input })
      return { requestId: input.requestId, operationId: 'restore-op', generation: 1 }
    },
    confirmRestore: async (input) => {
      calls.push({ name: 'confirmRestore', input })
      return { requestId: input.requestId, operationId: 'restore-op', generation: 2 }
    },
    queryMaintenance: async (ref) => {
      calls.push({ name: 'queryMaintenance', ref })
      return currentStatus
        ? { state: 'found', status: currentStatus }
        : { state: 'unknown' }
    },
    cancelMaintenance: async (ref) => {
      calls.push({ name: 'cancelMaintenance', ref })
      return { accepted: true, state: 'cancelled' }
    },
    getWebdavConfig: async () => {
      webdavCalls.push({ name: 'getWebdavConfig' })
      return {
        available: true,
        config: {
          configured: true,
          url: 'https://dav.example/backup/',
          username: 'teacher',
          passwordAvailable: true,
        },
      }
    },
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
      return {
        versions: [
          {
            name: 'kgm-backup-20261119T120000Z-' + 'a'.repeat(32) + '.kgmbackup',
            size: 2048,
            modifiedAt: 'Wed, 19 Nov 2026 12:00:00 GMT',
          },
        ],
        endpointFingerprint: 'fingerprint-1',
      }
    },
    startWebdavBackup: async (input) => {
      webdavCalls.push({ name: 'startWebdavBackup', input })
      return { requestId: input.requestId, operationId: 'webdav-backup-op', generation: 1 }
    },
    startWebdavDownload: async (input) => {
      webdavCalls.push({ name: 'startWebdavDownload', input })
      return { requestId: input.requestId, operationId: 'webdav-download-op', generation: 1 }
    },
    releaseWebdavSelection: async (selectionId) => {
      webdavCalls.push({ name: 'releaseWebdavSelection', selectionId })
      return { released: true }
    },
  }
  Object.assign(host, overrides)
  return {
    host,
    calls,
    webdavCalls,
    setStatus: (value) => {
      currentStatus = value
    },
  }
}

function lastStart(calls, name) {
  return calls.filter((call) => call.name === name).at(-1)?.input
}

function nextcloudOverrides(calls) {
  const ncCalls = []
  return {
    ncCalls,
    getNextcloudConfig: async () => {
      ncCalls.push('get')
      return {
        available: true,
        config: {
          configured: true,
          url: 'https://nextcloud.example/remote.php/dav/files/teacher/',
          username: 'teacher',
          passwordAvailable: true,
        },
      }
    },
    saveNextcloudConfig: async (input) => {
      ncCalls.push('save')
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
    listNextcloudVersions: async () => {
      ncCalls.push('list')
      return {
        versions: [
          {
            name: 'kgm-backup-20261119T120000Z-' + 'c'.repeat(32) + '.kgmbackup',
            size: 4096,
            modifiedAt: 'Wed, 19 Nov 2026 12:00:00 GMT',
          },
        ],
        endpointFingerprint: 'nextcloud-fingerprint',
      }
    },
    startNextcloudBackup: async (input) => {
      ncCalls.push('backup')
      return {
        requestId: input.requestId,
        operationId: 'nextcloud-backup-op',
        generation: 1,
      }
    },
    startNextcloudDownload: async (input) => {
      ncCalls.push('download')
      return {
        requestId: input.requestId,
        operationId: 'nextcloud-download-op',
        generation: 1,
      }
    },
  }
}

function scheduleOverrides(calls, destination = 'local') {
  return {
    getBackupSchedule: async () => ({
      enabled: false,
      destination,
      local_time: '02:00',
      interval_hours: 24,
      interval_days: 1,
      folder_display: destination === 'local' ? '合成备份文件夹' : undefined,
      encrypted: true,
      include_ai_config: false,
      last_success: '2026-11-28T02:00:00Z',
      last_error: null,
    }),
    setBackupSchedule: async (input) => {
      calls.push({ name: 'setBackupSchedule', input })
      return {
        enabled: input.enabled,
        destination: input.destination,
        local_time: input.local_time,
        interval_hours: input.interval_hours,
        interval_days: Math.max(1, Math.floor(input.interval_hours / 24) || 1),
        folder_display: '合成备份文件夹',
        encrypted: input.explicit_plaintext !== true,
        include_ai_config:
          input.explicit_plaintext !== true && input.include_ai_config === true,
        last_success: null,
        last_error: null,
      }
    },
    chooseBackupScheduleFolder: async () => ({
      folderId: 'folder-nextcloud-test',
      displayName: '合成备份文件夹',
    }),
  }
}

async function mountPanel(options = {}) {
  const harness = new Harness()
  const mounted = harness.mount(options)
  await flush()
  return { ...mounted, harness }
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

async function testSetupOnlyOffersRestoreAndCancelLeavesIdle() {
  const fake = makeHost({
    chooseRestoreSource: async () => ({ ok: false, canceled: true }),
  })
  const { state, unmount } = await mountPanel({
    mode: 'setup',
    host: fake.host,
  })
  assert.equal(state.canStartBackup.value, false)
  assert.equal(state.canStartRestore.value, true)
  // The shared panel's setup title names both sources; the local action keeps
  // its explicit local wording below.
  assert.equal(state.title.value, '从备份恢复')
  await state.chooseBackupTarget()
  assert.equal(fake.calls.length, 0, 'setup must not offer backup')
  await state.chooseRestoreSource()
  assert.equal(state.phase.value, 'idle')
  assert.equal(state.error.value, null)
  assert.equal(state.selection.value, null)
  unmount()
  ok('setup mode offers restore only; native cancel leaves idle')
}

async function testBackupPasswordChoiceNeverDowngrades() {
  const fake = makeHost()
  const { state, emitted, unmount } = await mountPanel({ host: fake.host })
  await state.chooseBackupTarget()
  assert.equal(state.phase.value, 'password')
  assert.equal(state.passwordChoice.value, null)
  await state.submitCredentials()
  assert.equal(state.error.value.code, 'PASSWORD_MODE_REQUIRED')
  assert.equal(fake.calls.filter((c) => c.name === 'startBackup').length, 0)
  await state.cancel()
  assert.equal(state.phase.value, 'idle')
  assert.equal(state.error.value, null)
  assert.equal(state.backupTarget.value, null)
  await state.chooseBackupTarget()

  state.choosePasswordMode('password')
  await state.submitCredentials()
  assert.equal(state.error.value.code, 'PASSWORD_REQUIRED')
  assert.equal(fake.calls.filter((c) => c.name === 'startBackup').length, 0)

  state.choosePasswordMode('plaintext')
  await state.submitCredentials()
  assert.equal(state.error.value.code, 'PLAINTEXT_NOT_ACKNOWLEDGED')
  assert.equal(fake.calls.filter((c) => c.name === 'startBackup').length, 0)

  state.plaintextAcknowledged.value = true
  // A plaintext backup never carries the AI key, even if the checkbox state
  // were somehow left on: the panel only offers it for password packages.
  state.includeAiConfig.value = true
  await state.submitCredentials()
  const start = lastStart(fake.calls, 'startBackup')
  assert.equal(start.password, null)
  assert.equal(start.explicitPlaintext, true)
  assert.equal(
    'includeAiConfig' in start ? start.includeAiConfig : false,
    false,
    'plaintext backup carries no AI key',
  )
  assert.equal(state.phase.value, 'creating')
  assert.match(state.progressText.value, /创建完整备份/)
  assert.equal(state.password.value, '')
  fake.setStatus(
    status({ kind: 'backup', phase: 'completed', operationId: 'backup-op' }),
  )
  await new Promise((resolve) => setTimeout(resolve, 400))
  await flush()
  const completed = emitted.filter(([event]) => event === 'completed').at(-1)?.[1]
  assert.equal(completed.kind, 'backup')
  assert.equal(completed.target, 'local')
  unmount()
  ok('backup requires explicit password/plaintext choice and never downgrades')
}

async function testRestorePasswordCancelLeavesIdle() {
  const fake = makeHost()
  const { state, unmount } = await mountPanel({ host: fake.host })
  await state.chooseRestoreSource()
  assert.equal(state.phase.value, 'password')
  await state.cancel()
  assert.equal(state.phase.value, 'idle')
  assert.equal(state.error.value, null)
  assert.equal(state.selection.value, null)
  assert.equal(fake.calls.filter((c) => c.name === 'startRestoreVerify').length, 0)
  unmount()
  ok('restore password can be cancelled without starting or reporting failure')
}

async function testSelectingCancelIgnoresLateSelection() {
  const fake = makeHost()
  const pending = deferred()
  fake.host.chooseRestoreSource = () => pending.promise
  const { state, unmount } = await mountPanel({ host: fake.host })
  const choosePromise = state.chooseRestoreSource()
  await flush()
  assert.equal(state.phase.value, 'selecting')
  await state.cancel()
  assert.equal(state.phase.value, 'idle')
  pending.resolve({
    ok: true,
    selection: {
      selectionId: 'selection-1',
      displayName: 'backup.kgmbackup',
      encrypted: false,
    },
  })
  await choosePromise
  await flush()
  assert.equal(state.phase.value, 'idle')
  assert.equal(state.selection.value, null)
  unmount()
  ok('selecting can be cancelled and a late native choice is ignored')
}

async function testOldCancelReplyCannotCancelNewOperation() {
  const fake = makeHost({
    chooseRestoreSource: async () => ({
      ok: true,
      selection: {
        selectionId: 'selection-1',
        displayName: 'backup.kgmbackup',
        encrypted: false,
      },
    }),
  })
  const a = deferred()
  const b = deferred()
  let cancelCalls = 0
  fake.host.cancelMaintenance = async () => {
    cancelCalls += 1
    return cancelCalls === 1 ? a.promise : b.promise
  }
  let startNumber = 0
  fake.host.startRestoreVerify = async (input) => {
    fake.calls.push({ name: 'startRestoreVerify', input })
    startNumber += 1
    return {
      requestId: input.requestId,
      operationId: `operation-${startNumber}`,
      generation: startNumber,
    }
  }
  const { state, props, unmount } = await mountPanel({ host: fake.host })
  await state.chooseRestoreSource()
  const firstCancel = state.cancel()
  const duplicateCancel = state.cancel()
  await flush()
  a.resolve({ accepted: true, state: 'cancelled' })
  await firstCancel
  assert.equal(state.phase.value, 'cancelled')
  props.open = false
  await flush()
  props.open = true
  await flush()
  await state.chooseRestoreSource()
  assert.equal(state.operation.value?.operationId, 'operation-2')
  const before = state.phase.value
  b.resolve({ accepted: true, state: 'cancelled' })
  await duplicateCancel
  await flush()
  assert.equal(state.phase.value, before)
  assert.equal(state.operation.value?.operationId, 'operation-2')
  assert.equal(cancelCalls, 1, 'duplicate cancel should reuse the own request')
  unmount()
  ok('retired/duplicate cancel replies cannot cancel a reopened operation')
}

async function testIrreversiblePhaseDoesNotRegress() {
  const fake = makeHost()
  const { state, unmount } = await mountPanel({ host: fake.host })
  state.operation.value = {
    requestId: 'bound',
    operationId: 'same-operation',
    generation: 7,
  }
  state.phase.value = 'reopening'
  state.adoptStatus(
    status({
      requestId: 'bound',
      operationId: 'same-operation',
      generation: 7,
      phase: 'switching',
    }),
  )
  assert.equal(state.phase.value, 'reopening')
  unmount()
  ok('a late switching status cannot regress reopening')
}

async function testForeignConfirmationReplyIsQueriedNotAdopted() {
  const fake = makeHost()
  fake.host.confirmRestore = async (input) => {
    fake.calls.push({ name: 'confirmRestore', input })
    return {
      requestId: 'retired-request',
      operationId: 'different-operation',
      generation: 99,
    }
  }
  const { state, unmount } = await mountPanel({ host: fake.host })
  state.kind.value = 'restore'
  state.phase.value = 'preview'
  state.operation.value = {
    requestId: 'verify',
    operationId: 'preview-operation',
    generation: 1,
  }
  state.preview.value = {
    displayName: 'synthetic',
    createdAt: 'x',
    appVersion: 'x',
    formatVersion: 1,
    dbRevision: 'x',
    confirmationToken: 'synthetic-token',
    counts: { plans: 0, observations: 0, photos: 0 },
    credentialAvailability: 'unknown',
  }
  state.confirmChecked.value = true
  await state.confirmRestoreAction()
  assert.notEqual(state.operation.value?.operationId, 'different-operation')
  assert.equal(state.operation.value?.operationId, 'preview-operation')
  const confirm = fake.calls.find((c) => c.name === 'confirmRestore')?.input
  const query = fake.calls.find(
    (c) =>
      c.name === 'queryMaintenance' &&
      c.ref.requestId === confirm.requestId,
  )
  assert.ok(query, 'foreign reply must be re-queried by our own requestId')
  assert.equal(
    fake.calls.filter((c) => c.name === 'confirmRestore').length,
    1,
    'no second confirm',
  )
  unmount()
  ok('foreign confirmation reply is not adopted; own request is queried once')
}

async function testBackupPasswordIsTransient() {
  const fake = makeHost()
  const { state, unmount } = await mountPanel({ host: fake.host })
  await state.chooseBackupTarget()
  state.choosePasswordMode('password')
  state.password.value = 'temporary-secret'
  await state.submitCredentials()
  const start = lastStart(fake.calls, 'startBackup')
  assert.equal(start.password, 'temporary-secret')
  assert.equal(start.explicitPlaintext, false)
  assert.equal(state.password.value !== 'temporary-secret', true)
  unmount()
  ok('password is cleared after start and kept out of state DTO')
}

async function testWrongPasswordCanRetryWithNewRequest() {
  const fake = makeHost()
  const { state, unmount } = await mountPanel({ host: fake.host })
  await state.chooseRestoreSource() // encrypted -> password
  assert.equal(state.phase.value, 'password')
  state.password.value = 'wrong'
  await state.submitCredentials()
  const first = lastStart(fake.calls, 'startRestoreVerify')
  assert.ok(first.requestId)
  fake.setStatus(
    status({
      requestId: first.requestId,
      phase: 'password',
      error: {
        code: 'WRONG_PASSWORD',
        message: '密码不正确',
        committed: false,
        nextAction: 'retry_password',
      },
    }),
  )
  await state.refreshStatus()
  assert.equal(state.phase.value, 'password')
  assert.equal(state.selection.value?.selectionId, 'selection-1')
  assert.equal(state.password.value, '')
  assert.equal(state.error.value?.code, 'WRONG_PASSWORD')

  state.password.value = 'correct'
  await state.submitCredentials()
  const starts = fake.calls.filter((c) => c.name === 'startRestoreVerify')
  assert.equal(starts.length, 2)
  assert.notEqual(starts[0].input.requestId, starts[1].input.requestId)
  unmount()
  ok('wrong password returns to password with same selection and a new request id')
}

async function testRestorePreviewConfirmAndReopen() {
  const fake = makeHost()
  const { state, emitted, unmount } = await mountPanel({ host: fake.host })
  fake.host.chooseRestoreSource = async () => ({
    ok: true,
    selection: {
      selectionId: 'selection-1',
      displayName: 'backup.kgmbackup',
      encrypted: false,
    },
  })
  await state.chooseRestoreSource()
  const verify = lastStart(fake.calls, 'startRestoreVerify')
  fake.setStatus(
    status({
      requestId: verify.requestId,
      phase: 'preview',
      preview: {
        displayName: 'backup.kgmbackup',
        createdAt: '2026-10-31T00:00:00Z',
        appVersion: '1.0.0',
        formatVersion: 1,
        dbRevision: '20261025_0006_local_game_observations',
        confirmationToken: 'confirm-token',
        counts: { plans: 1, observations: 2, photos: 3 },
        credentialAvailability: 'needs_reentry',
      },
    }),
  )
  await state.refreshStatus()
  assert.equal(state.phase.value, 'preview')
  assert.equal(state.canConfirmPreview.value, false)
  state.confirmChecked.value = true
  assert.equal(state.canConfirmPreview.value, true)
  await state.confirmRestoreAction()
  const confirm = fake.calls.find((c) => c.name === 'confirmRestore')?.input
  assert.ok(confirm.requestId)
  assert.equal(confirm.confirmationToken, 'confirm-token')
  assert.equal(state.phase.value, 'waiting')
  fake.setStatus(
    status({
      requestId: confirm.requestId,
      generation: 2,
      phase: 'protection',
      protection: { displayText: 'C:/private/protection' },
    }),
  )
  await state.refreshStatus()
  assert.equal(state.protection.value?.displayText, 'C:/private/protection')
  fake.setStatus(
    status({
      requestId: confirm.requestId,
      generation: 2,
      phase: 'completed',
      reopened: true,
    }),
  )
  await state.refreshStatus()
  assert.equal(state.phase.value, 'completed')
  assert.equal(emitted.filter(([event]) => event === 'recovered').length, 1)
  const completed = emitted.find(([event]) => event === 'completed')?.[1]
  assert.equal(completed.kind, 'restore')
  assert.equal(completed.reopened, true)
  unmount()
  ok('preview requires confirmation, then protection is shown and recovered follows reopened')
}

async function testPreviewCanBeCancelled() {
  const fake = makeHost()
  const { state, emitted, unmount } = await mountPanel({ host: fake.host })
  fake.host.chooseRestoreSource = async () => ({
    ok: true,
    selection: {
      selectionId: 'selection-1',
      displayName: 'backup.kgmbackup',
      encrypted: false,
    },
  })
  await state.chooseRestoreSource()
  const verify = lastStart(fake.calls, 'startRestoreVerify')
  fake.setStatus(
    status({
      requestId: verify.requestId,
      phase: 'preview',
      preview: {
        displayName: 'backup.kgmbackup',
        createdAt: 'x',
        appVersion: '1',
        formatVersion: 1,
        dbRevision: 'rev',
        confirmationToken: 'token',
        counts: { plans: 0, observations: 0, photos: 0 },
        credentialAvailability: 'unknown',
      },
    }),
  )
  await state.refreshStatus()
  assert.equal(state.phase.value, 'preview')
  await state.cancel()
  assert.equal(state.phase.value, 'cancelled')
  assert.equal(emitted.filter(([event]) => event === 'completed').length, 0)
  unmount()
  ok('preview is cancellable and cancellation is not a completion')
}

async function testStartLostReplyQueriesSameRequestOnly() {
  const fake = makeHost()
  const lost = deferred()
  fake.host.startRestoreVerify = async (input) => {
    fake.calls.push({ name: 'startRestoreVerify', input })
    return lost.promise
  }
  const harness = new Harness()
  const mounted = harness.mount({ host: fake.host })
  await flush()
  const { state, unmount } = mounted
  state.selection.value = {
    selectionId: 'selection-1',
    displayName: 'backup.kgmbackup',
    encrypted: false,
  }
  const startPromise = state.startRestoreVerify()
  await flush()
  const start = lastStart(fake.calls, 'startRestoreVerify')
  assert.ok(start.requestId)
  fake.setStatus(
    status({
      requestId: start.requestId,
      phase: 'completed',
      reopened: true,
    }),
  )
  lost.reject(new Error('reply lost'))
  await startPromise
  await flush()
  const starts = fake.calls.filter((c) => c.name === 'startRestoreVerify')
  assert.equal(starts.length, 1, 'no second start')
  const query = fake.calls.find((c) => c.name === 'queryMaintenance')
  assert.equal(query.ref.requestId, start.requestId)
  assert.equal(query.ref.operationId, undefined)
  assert.equal(state.phase.value, 'completed')
  assert.equal(harness.events('recovered').length, 1)
  unmount()
  ok('lost start reply queries by the same requestId; never starts twice')
}

async function testPendingStartRejectsWrongRequestAndOldStatus() {
  const fake = makeHost()
  fake.host.startRestoreVerify = async (input) => {
    fake.calls.push({ name: 'startRestoreVerify', input })
    throw new Error('reply lost')
  }
  const { state, unmount } = await mountPanel({ host: fake.host })
  fake.host.chooseRestoreSource = async () => ({
    ok: true,
    selection: {
      selectionId: 'selection-1',
      displayName: 'backup.kgmbackup',
      encrypted: false,
    },
  })
  await state.chooseRestoreSource()
  const start = lastStart(fake.calls, 'startRestoreVerify')
  fake.setStatus(
    status({
      requestId: 'wrong-request',
      phase: 'preview',
    }),
  )
  await state.recheckStart()
  assert.equal(state.phase.value, 'verifying')
  assert.equal(state.operation.value, null)
  fake.setStatus(
    status({
      requestId: start.requestId,
      operationId: 'restore-op',
      generation: 1,
      phase: 'verifying',
      stale: true,
    }),
  )
  await state.recheckStart()
  assert.equal(state.operation.value, null)
  fake.setStatus(
    status({
      requestId: start.requestId,
      operationId: 'restore-op',
      generation: 1,
      phase: 'preview',
      preview: {
        displayName: 'backup.kgmbackup',
        createdAt: 'x',
        appVersion: '1',
        formatVersion: 1,
        dbRevision: 'rev',
        confirmationToken: 'token',
        counts: { plans: 0, observations: 0, photos: 0 },
        credentialAvailability: 'unknown',
      },
    }),
  )
  await state.recheckStart()
  assert.equal(state.phase.value, 'preview')
  assert.equal(state.operation.value?.operationId, 'restore-op')
  unmount()
  ok('wrong request/stale replies are ignored; correct pending reply is adopted')
}

async function testOldOperationGenerationRepliesAreIgnored() {
  const fake = makeHost()
  const { state, unmount } = await mountPanel({ host: fake.host })
  fake.host.chooseRestoreSource = async () => ({
    ok: true,
    selection: {
      selectionId: 'selection-1',
      displayName: 'backup.kgmbackup',
      encrypted: false,
    },
  })
  await state.chooseRestoreSource()
  const start = lastStart(fake.calls, 'startRestoreVerify')
  assert.equal(state.phase.value, 'verifying')
  fake.setStatus(
    status({
      requestId: start.requestId,
      operationId: 'other-operation',
      generation: 1,
      phase: 'preview',
    }),
  )
  await state.refreshStatus()
  assert.equal(state.phase.value, 'verifying')
  fake.setStatus(
    status({
      requestId: start.requestId,
      operationId: 'restore-op',
      generation: 99,
      phase: 'preview',
    }),
  )
  await state.refreshStatus()
  assert.equal(state.phase.value, 'verifying')
  unmount()
  ok('old operation/generation replies do not advance state')
}

async function testSwitchingCancelWaitsForTerminalState() {
  const fake = makeHost()
  fake.host.cancelMaintenance = async (ref) => {
    fake.calls.push({ name: 'cancelMaintenance', ref })
    return { accepted: false, state: 'too_late' }
  }
  const { state, emitted, unmount } = await mountPanel({ host: fake.host })
  fake.host.chooseRestoreSource = async () => ({
    ok: true,
    selection: {
      selectionId: 'selection-1',
      displayName: 'backup.kgmbackup',
      encrypted: false,
    },
  })
  await state.chooseRestoreSource()
  const start = lastStart(fake.calls, 'startRestoreVerify')
  fake.setStatus(
    status({
      requestId: start.requestId,
      phase: 'switching',
    }),
  )
  await state.refreshStatus()
  await state.cancel()
  const cancelCall = fake.calls.find((c) => c.name === 'cancelMaintenance')
  assert.equal(cancelCall.ref.operationId, 'restore-op')
  assert.equal(cancelCall.ref.generation, 1)
  assert.equal(state.phase.value, 'switching')
  assert.equal(state.cancelRequested.value, true)
  assert.equal(emitted.filter(([event]) => event === 'completed').length, 0)
  fake.setStatus(
    status({
      requestId: start.requestId,
      phase: 'completed',
      reopened: true,
    }),
  )
  await state.refreshStatus()
  assert.equal(state.phase.value, 'completed')
  unmount()
  ok('cancel during switching stays switching and waits for the real terminal state')
}

async function testReopenFailIsCommittedNotUnchanged() {
  const fake = makeHost()
  const { state, emitted, unmount } = await mountPanel({ host: fake.host })
  fake.host.chooseRestoreSource = async () => ({
    ok: true,
    selection: {
      selectionId: 'selection-1',
      displayName: 'backup.kgmbackup',
      encrypted: false,
    },
  })
  await state.chooseRestoreSource()
  const start = lastStart(fake.calls, 'startRestoreVerify')
  fake.setStatus(
    status({
      requestId: start.requestId,
      phase: 'protection',
      protection: { displayText: 'protected-copy-label' },
    }),
  )
  await state.refreshStatus()
  fake.setStatus(
    status({
      requestId: start.requestId,
      phase: 'error',
      error: {
        code: 'REOPEN_FAILED',
        message: 'host detail',
        committed: true,
        nextAction: 'restart_app',
      },
    }),
  )
  await state.refreshStatus()
  assert.equal(state.phase.value, 'error')
  assert.equal(state.errorTextValue.value, '资料已恢复，重新打开失败，请重启应用')
  assert.equal(state.protection.value?.displayText, 'protected-copy-label')
  assert.equal(emitted.filter(([event]) => event === 'recovered').length, 0)
  unmount()
  ok('reopen failure keeps committed wording and protection location')
}

async function testBusyDoesNotDisableOwnCancel() {
  const fake = makeHost()
  const { state, harness, unmount } = await mountPanel({ host: fake.host })
  fake.host.chooseRestoreSource = async () => ({
    ok: true,
    selection: {
      selectionId: 'selection-1',
      displayName: 'backup.kgmbackup',
      encrypted: false,
    },
  })
  await state.chooseRestoreSource()
  const start = lastStart(fake.calls, 'startRestoreVerify')
  fake.setStatus(
    status({
      requestId: start.requestId,
      phase: 'waiting',
      progress: { stage: '复制中', done: 2, indeterminate: true },
    }),
  )
  await state.refreshStatus()
  assert.equal(state.busy.value, true)
  assert.equal(state.blocking.value, true)
  assert.equal(harness.events('busy').at(-1), true)
  assert.equal(harness.events('blocking').at(-1), true)
  assert.equal(state.canCancel.value, true)
  assert.equal(state.progressPercentValue.value, null)
  assert.match(state.progressText.value, /复制中/)
  unmount()
  ok('own busy does not disable cancel or fabricate a percentage')
}

async function testEmbeddedIdleUnblocksShellWhileOperationsAndStandaloneStillBlock() {
  // Production shell shape: Settings embeds the panel with open=true for the
  // whole visit.  Idle must not emit blocking=true, or Settings → AI settings
  // and every shell close/leave guard is refused.
  const embeddedHarness = new Harness()
  const embedded = embeddedHarness.mount({
    embedded: true,
    host: makeHost().host,
  })
  await vue.nextTick()
  assert.equal(embedded.state.busy.value, false)
  assert.equal(embedded.state.blocking.value, false)
  assert.equal(embeddedHarness.events('busy').at(-1), false)
  assert.equal(embeddedHarness.events('blocking').at(-1), false)
  const shellLockedFromIdle = embeddedHarness.events('blocking').at(-1) === true
  assert.equal(shellLockedFromIdle, false, 'idle entry keeps settings/AI reachable')
  await flush()
  assert.equal(embedded.state.blocking.value, false)

  // A real unknown pending start and an active preview still lock the shell.
  embedded.state.pendingRequestId.value = 'unknown-request'
  await vue.nextTick()
  assert.equal(embedded.state.busy.value, true)
  assert.equal(embedded.state.blocking.value, true)
  assert.equal(embeddedHarness.events('blocking').at(-1), true)
  embedded.state.pendingRequestId.value = ''
  embedded.state.phase.value = 'preview'
  await vue.nextTick()
  assert.equal(embedded.state.busy.value, true)
  assert.equal(embedded.state.blocking.value, true)

  // Terminal states unlock again; no permanent embedded lock remains.
  embedded.state.phase.value = 'completed'
  await vue.nextTick()
  assert.equal(embedded.state.busy.value, false)
  assert.equal(embedded.state.blocking.value, false)
  assert.equal(embeddedHarness.events('blocking').at(-1), false)
  embedded.unmount()

  // The standalone dialog keeps its old idle-blocking behavior.
  const standaloneHarness = new Harness()
  const standalone = standaloneHarness.mount({
    embedded: false,
    host: makeHost().host,
  })
  await vue.nextTick()
  assert.equal(standalone.state.busy.value, false)
  assert.equal(standalone.state.blocking.value, true)
  assert.equal(standaloneHarness.events('blocking').at(-1), true)
  standalone.unmount()
  ok('embedded idle leaves shell/AI reachable; pending/active and standalone still block')
}

async function testUnmountIgnoresLateStartReply() {
  const fake = makeHost()
  const pending = deferred()
  fake.host.startRestoreVerify = async (input) => {
    fake.calls.push({ name: 'startRestoreVerify', input })
    return pending.promise
  }
  const harness = new Harness()
  const mounted = harness.mount({ host: fake.host })
  await flush()
  const { state, unmount } = mounted
  state.selection.value = {
    selectionId: 'selection-1',
    displayName: 'backup.kgmbackup',
    encrypted: false,
  }
  const startPromise = state.startRestoreVerify()
  await flush()
  unmount()
  pending.resolve({
    requestId: lastStart(fake.calls, 'startRestoreVerify').requestId,
    operationId: 'restore-op',
    generation: 1,
  })
  await startPromise
  await flush()
  assert.equal(state.phase.value, 'verifying')
  assert.equal(harness.events('completed').length, 0)
  assert.equal(harness.events('recovered').length, 0)
  ok('late start reply after unmount changes no state and emits no success')
}

async function testProtectionTextIsPlainAndNoVHtml() {
  const source = fs.readFileSync(panelFile, 'utf8')
  assert.equal(source.includes('v-html'), false)
  assert.equal(source.includes('window.pywebview'), false)
  assert.equal(source.includes('payload_base64'), false)
  assert.equal(source.includes('save_docx'), false)
  assert.equal(source.includes('fetch('), false)
  const fake = makeHost()
  const { state, unmount } = await mountPanel({ host: fake.host })
  fake.host.chooseRestoreSource = async () => ({
    ok: true,
    selection: {
      selectionId: 'selection-1',
      displayName: 'backup.kgmbackup',
      encrypted: false,
    },
  })
  await state.chooseRestoreSource()
  const start = lastStart(fake.calls, 'startRestoreVerify')
  fake.setStatus(
    status({
      requestId: start.requestId,
      phase: 'protection',
      protection: { displayText: '<b>not html</b> C:/private/copy' },
    }),
  )
  await state.refreshStatus()
  assert.equal(state.protection.value?.displayText, '<b>not html</b> C:/private/copy')
  unmount()
  ok('protection location is plain text; no v-html')
}

async function testNativeSelectionCancelIsNotFailure() {
  const fake = makeHost({
    chooseRestoreSource: async () => ({ ok: false, canceled: true }),
  })
  const { state, emitted, unmount } = await mountPanel({ host: fake.host })
  await state.chooseRestoreSource()
  assert.equal(state.phase.value, 'idle')
  assert.equal(state.error.value, null)
  assert.equal(emitted.filter(([event]) => event === 'completed').length, 0)
  unmount()
  ok('native chooser cancel is silent idle, not success/failure')
}

// ---------------------------------------------------------------------------
// WebDAV (remote backup / cross-machine restore)
// ---------------------------------------------------------------------------

async function testWebdavWrongPasswordKeepsConfigFormAndShowsError() {
  const fake = makeHost()
  fake.host.saveWebdavConfig = async (input) => {
    fake.webdavCalls.push({ name: 'saveWebdavConfig', input })
    throw new Error('WebDAV 用户名或密码不正确，或没有访问权限')
  }
  const { state, unmount } = await mountPanel({ host: fake.host })
  state.openWebdavConfig()
  state.webdavUrl.value = 'https://dav.example/backup/'
  state.webdavUsername.value = 'teacher'
  state.webdavPassword.value = 'wrong'
  await state.saveWebdavConfigAction()
  await flush()
  assert.equal(state.webdavView.value, 'config')
  assert.match(state.webdavError.value, /用户名或密码/)
  assert.equal(state.webdavUrl.value, 'https://dav.example/backup/')
  assert.equal(state.webdavUsername.value, 'teacher')
  assert.equal(state.webdavPassword.value, 'wrong')
  unmount()
  ok('WebDAV wrong password keeps the form and shows the reason')
}

async function testWebdavEmptyVersionListIsUnderstandable() {
  const fake = makeHost({
    listWebdavVersions: async () => {
      fake.webdavCalls.push({ name: 'listWebdavVersions' })
      return { versions: [], endpointFingerprint: 'fingerprint-1' }
    },
  })
  const { state, unmount } = await mountPanel({ host: fake.host })
  await state.openWebdavVersions()
  await flush()
  assert.equal(state.webdavView.value, 'versions')
  assert.equal(state.webdavError.value, '')
  assert.match(state.webdavNotice.value, /还没有可恢复/)
  assert.equal(state.webdavSelected.value, null)
  unmount()
  ok('empty WebDAV version list has a readable state')
}

async function testWebdavDownloadHandoffWrongPasswordRetryAndCancel() {
  const fake = makeHost()
  const { state, unmount } = await mountPanel({ host: fake.host })
  const versionName = 'kgm-backup-20261119T120000Z-' + 'a'.repeat(32) + '.kgmbackup'
  await state.openWebdavVersions()
  await flush()
  assert.equal(state.webdavVersions.value.length, 1)
  state.selectWebdavVersion(state.webdavVersions.value[0])
  fake.setStatus(
    status({ phase: 'downloading', kind: 'restore', operationId: 'webdav-download-op' }),
  )
  await state.downloadWebdavVersion()
  await new Promise((resolve) => setTimeout(resolve, 400))
  await flush()

  const selection = {
    selectionId: 'webdav-sel-1',
    displayName: versionName,
    encrypted: true,
  }
  fake.setStatus(
    status({
      phase: 'downloaded',
      kind: 'restore',
      operationId: 'webdav-download-op',
      selection,
    }),
  )
  await new Promise((resolve) => setTimeout(resolve, 400))
  await flush()
  assert.equal(state.phase.value, 'password')
  assert.equal(state.selection.value.selectionId, 'webdav-sel-1')
  const downloadStart = fake.webdavCalls
    .filter((call) => call.name === 'startWebdavDownload')
    .at(-1)
  assert.equal(downloadStart.input.versionName, versionName)
  assert.equal(downloadStart.input.endpointFingerprint, 'fingerprint-1')

  state.password.value = 'wrong'
  await state.submitCredentials()
  await flush()
  const firstVerify = lastStart(fake.calls, 'startRestoreVerify')
  assert.equal(firstVerify.selectionId, 'webdav-sel-1')

  fake.setStatus(
    status({
      phase: 'password',
      kind: 'restore',
      operationId: 'restore-op',
      error: {
        code: 'WRONG_PASSWORD',
        message: '密码不正确，请重新输入',
        committed: false,
        nextAction: 'retry_password',
      },
    }),
  )
  await new Promise((resolve) => setTimeout(resolve, 400))
  await flush()
  assert.equal(state.phase.value, 'password')
  assert.equal(state.selection.value.selectionId, 'webdav-sel-1')
  assert.equal(
    fake.webdavCalls.filter((call) => call.name === 'releaseWebdavSelection').length,
    0,
  )

  await state.cancel()
  await flush()
  const released = fake.webdavCalls
    .filter((call) => call.name === 'releaseWebdavSelection')
    .at(-1)
  assert.equal(released.selectionId, 'webdav-sel-1')
  assert.equal(state.phase.value, 'idle')
  unmount()
  ok('WebDAV download hands off, wrong password keeps it, cancel releases it')
}

async function testWebdavPlaintextDownloadShowsHintAndVerifiesDirectly() {
  const fake = makeHost()
  const { state, unmount } = await mountPanel({ host: fake.host })
  const versionName = 'kgm-backup-20261119T120000Z-' + 'a'.repeat(32) + '.kgmbackup'
  await state.openWebdavVersions()
  await flush()
  state.selectWebdavVersion(state.webdavVersions.value[0])
  fake.setStatus(
    status({ phase: 'downloading', kind: 'restore', operationId: 'webdav-download-op' }),
  )
  await state.downloadWebdavVersion()
  await new Promise((resolve) => setTimeout(resolve, 400))
  await flush()

  // 2026-11-26 decision: a no-password remote package is a clear, explicitly
  // shown state — the panel shows the hint and continues to verify without a
  // password prompt, never silently treating it as encrypted.
  fake.setStatus(
    status({
      phase: 'downloaded',
      kind: 'restore',
      operationId: 'webdav-download-op',
      selection: {
        selectionId: 'webdav-sel-plain',
        displayName: versionName,
        encrypted: false,
      },
    }),
  )
  await new Promise((resolve) => setTimeout(resolve, 400))
  await flush()
  assert.equal(state.selection.value.selectionId, 'webdav-sel-plain')
  assert.match(state.webdavPlaintextNotice.value, /未加密/)
  assert.match(state.webdavPlaintextNotice.value, /TLS/)
  // The verify starts immediately with no password.
  const verify = lastStart(fake.calls, 'startRestoreVerify')
  assert.equal(verify.selectionId, 'webdav-sel-plain')
  assert.equal(verify.password, null)
  unmount()
  ok('plaintext WebDAV download shows the clear hint and verifies without a password')
}

async function testWebdavBackupOffersPasswordOrAcknowledgedPlaintext() {
  const fake = makeHost()
  const { state, emitted, unmount } = await mountPanel({ host: fake.host })
  await flush()
  assert.equal(state.canStartWebdavBackup.value, true)
  state.openWebdavBackupChoice()
  assert.equal(state.phase.value, 'password')
  // Neither choice made yet: submission is refused before any host call.
  assert.equal(state.canSubmitCredentials.value, false)
  await state.submitCredentials()
  assert.equal(
    fake.webdavCalls.filter((call) => call.name === 'startWebdavBackup').length,
    0,
  )
  // A password backup uploads encrypted as before.
  state.onPasswordMode('password')
  state.password.value = 'pw'
  assert.equal(state.canSubmitCredentials.value, true)
  await state.submitCredentials()
  await flush()
  const start = fake.webdavCalls
    .filter((call) => call.name === 'startWebdavBackup')
    .at(-1)
  assert.equal(start.input.password, 'pw')
  assert.equal(start.input.explicitPlaintext, false)
  assert.equal(state.phase.value, 'creating')
  fake.setStatus(
    status({ kind: 'backup', phase: 'completed', operationId: 'webdav-backup-op' }),
  )
  await new Promise((resolve) => setTimeout(resolve, 400))
  await flush()
  const completed = emitted.filter(([event]) => event === 'completed').at(-1)?.[1]
  assert.equal(completed.kind, 'backup')
  assert.equal(completed.target, 'webdav')

  // 2026-11-26 decision: the plaintext option is offered for WebDAV too, but
  // only an explicit acknowledgement submits it.
  state.phase.value = 'idle'
  state.openWebdavBackupChoice()
  state.onPasswordMode('plaintext')
  assert.equal(state.canSubmitCredentials.value, false)
  await state.submitCredentials()
  assert.equal(
    fake.webdavCalls.filter((call) => call.name === 'startWebdavBackup').length,
    1,
  )
  state.plaintextAcknowledged.value = true
  assert.equal(state.canSubmitCredentials.value, true)
  await state.submitCredentials()
  await flush()
  const plainStart = fake.webdavCalls
    .filter((call) => call.name === 'startWebdavBackup')
    .at(-1)
  assert.equal(plainStart.input.password, null)
  assert.equal(plainStart.input.explicitPlaintext, true)
  assert.equal(state.phase.value, 'creating')
  unmount()
  ok('WebDAV backup offers password or explicitly acknowledged plaintext')
}

async function testSetupModeCanRestoreFromWebdav() {
  const fake = makeHost()
  const { state, unmount } = await mountPanel({ mode: 'setup', host: fake.host })
  await flush()
  assert.equal(state.canStartWebdavBackup.value, false)
  assert.equal(state.canOpenWebdavVersions.value, true)
  await state.openWebdavVersions()
  assert.equal(state.webdavView.value, 'versions')
  unmount()
  ok('first setup can open WebDAV versions and restore')
}

async function testWebdavTemplateAlertsVisibleOutsideBranches() {
  const source = fs.readFileSync(panelFile, 'utf8')
  const configIndex = source.indexOf('data-d1="backup-webdav-config"')
  const versionsIndex = source.indexOf('data-d1="backup-webdav-versions"')
  const errorIndex = source.indexOf('data-d1="backup-webdav-error"')
  const noticeIndex = source.indexOf('data-d1="backup-webdav-notice"')
  assert.ok(configIndex > 0 && versionsIndex > 0)
  assert.ok(errorIndex > 0 && noticeIndex > 0)
  assert.ok(errorIndex < configIndex && errorIndex < versionsIndex)
  assert.ok(noticeIndex < configIndex && noticeIndex < versionsIndex)
  assert.match(source, /role="alert"/)
  const { descriptor } = parse(source, { filename: panelFile })
  const compiled = compileTemplate({
    source: descriptor.template.content,
    filename: panelFile,
    id: 'backup-panel-webdav',
  })
  assert.equal(compiled.errors.length, 0, String(compiled.errors))
  ok('WebDAV error/notice alerts stay visible in every WebDAV view')
}

async function testAutomaticScheduleAndFullOnlyManualBridge() {
  const source = fs.readFileSync(panelFile, 'utf8')
  assert.doesNotMatch(source, /full_interval_days|完整备份间隔/, 'no automatic full cycle remains in the page')
  const scheduleCalls = []
  const fake = makeHost({
    getBackupSchedule: async () => ({
      enabled: false,
      destination: 'local',
      local_time: '02:00',
      interval_hours: 24,
      interval_days: 1,
      encrypted: true,
      include_ai_config: true,
      last_success: null,
      last_error: null,
    }),
    setBackupSchedule: async (input) => {
      scheduleCalls.push({ name: 'set', input })
      return {
        enabled: input.enabled,
        destination: input.destination,
        local_time: input.local_time,
        interval_hours: input.interval_hours,
        interval_days: Math.max(1, Math.floor(input.interval_hours / 24) || 1),
        folder_display: 'D:\\合成的备份文件夹',
        encrypted: input.explicit_plaintext !== true,
        include_ai_config:
          input.explicit_plaintext !== true && input.include_ai_config === true,
        last_success: '2026-11-28T02:00:00Z',
        last_error: null,
      }
    },
    chooseBackupScheduleFolder: async () => {
      scheduleCalls.push({ name: 'folder' })
      return { folderId: 'folder-1', displayName: 'D:\\合成的备份文件夹' }
    },
  })
  const { state, unmount } = await mountPanel({ host: fake.host })
  assert.equal(state.scheduleAvailable.value, true)
  assert.equal(state.scheduleEnabled.value, false, 'the plan defaults to disabled')
  assert.equal(
    state.scheduleIncludeAiConfig.value,
    true,
    'editing/restart preserves the stored AI key opt-in',
  )
  await state.chooseScheduleFolder()
  state.scheduleEnabled.value = true
  state.scheduleTime.value = '03:30'
  state.scheduleIntervalHours.value = 6
  state.schedulePassword.value = 'schedule-pw'
  await state.saveSchedule()
  const saved = scheduleCalls.find((call) => call.name === 'set')?.input
  assert.equal(saved.enabled, true)
  assert.equal(saved.destination, 'local')
  assert.equal(saved.folder_id, 'folder-1')
  assert.equal(saved.local_time, '03:30')
  assert.equal(saved.interval_hours, 6, 'the interval is sent in hours')
  assert.equal('full_interval_days' in saved, false, 'the UI never sends an automatic full cycle')
  assert.equal(saved.password, 'schedule-pw')
  assert.equal(saved.explicit_plaintext, false)
  assert.equal(saved.include_ai_config, true, 'the opt-in is sent on save')
  assert.equal(state.scheduleIncludeAiConfig.value, true)
  assert.match(state.schedule?.value?.last_success ?? '', /2026-11-28/)
  assert.doesNotMatch(
    state.formatBackupDisplayDate(state.schedule?.value?.last_success),
    /GMT|UTC/,
    'the displayed success time is Chinese local time, not a raw remote value',
  )
  state.onScheduleMode('plaintext')
  assert.equal(
    state.scheduleIncludeAiConfig.value,
    false,
    'a plaintext plan never keeps the key opt-in',
  )

  // Manual backup always reaches the native start as a full package.
  await state.chooseBackupTarget()
  state.passwordChoice.value = 'plaintext'
  state.plaintextAcknowledged.value = true
  await state.startBackup()
  const manualStart = lastStart(fake.calls, 'startBackup')
  assert.equal('backupMode' in manualStart, false, 'the page no longer sends a backup mode')
  assert.equal(source.includes('data-d1="backup-mode"'), false)
  unmount()
  ok('automatic schedule keeps its fields and manual backup is always full')
}

async function testUnmountClearsWebdavPasswordAndReleasesSelection() {
  const fake = makeHost()
  const { state, unmount } = await mountPanel({ host: fake.host })
  await flush()
  state.webdavPassword.value = 'top-secret'
  state.webdavSelectionId.value = 'webdav-sel-9'
  unmount()
  await flush()
  assert.equal(state.webdavPassword.value, '')
  const released = fake.webdavCalls
    .filter((call) => call.name === 'releaseWebdavSelection')
    .at(-1)
  assert.equal(released.selectionId, 'webdav-sel-9')
  ok('unmount clears the WebDAV password and releases delivered staging')
}

async function testOperationTabsSeparateBackupAndRestore() {
  const cases = [
    { view: 'webdav-backup', localBackup: false, localRestore: false, webdavBackup: true, webdavRestore: false },
    { view: 'local-backup', localBackup: true, localRestore: false, webdavBackup: false, webdavRestore: false },
    { view: 'local-restore', localBackup: false, localRestore: true, webdavBackup: false, webdavRestore: false },
    { view: 'webdav-restore', localBackup: false, localRestore: false, webdavBackup: false, webdavRestore: true },
  ]
  for (const item of cases) {
    const fake = makeHost()
    const { state, unmount } = await mountPanel({ host: fake.host, view: item.view })
    await flush()
    assert.equal(state.showLocalBackupSection.value, item.localBackup, item.view)
    assert.equal(state.showLocalRestoreSection.value, item.localRestore, item.view)
    assert.equal(state.showWebdavBackupSection.value, item.webdavBackup, item.view)
    assert.equal(state.showWebdavRestoreSection.value, item.webdavRestore, item.view)
    assert.equal(state.canStartBackup.value, item.localBackup, item.view)
    assert.equal(state.canStartRestore.value, item.localRestore, item.view)
    assert.equal(state.canStartWebdavBackup.value, item.webdavBackup, item.view)
    assert.equal(state.canOpenWebdavVersions.value, item.webdavRestore, item.view)
    unmount()
  }
  const source = fs.readFileSync(panelFile, 'utf8')
  assert.match(source, /data-d1="backup-local-backup"/)
  assert.match(source, /data-d1="backup-local-restore"/)
  assert.match(source, /data-d1="backup-webdav-section"/)
  assert.match(source, /data-d1="backup-schedule-config"/)
  assert.doesNotMatch(source, /data-d1="backup-mode"/)
  assert.doesNotMatch(source, /创建增量|backupMode/)
  ok('four backup/restore tabs gate their own operations and show no incremental option')
}

async function testLegacyNextcloudScheduleIsPreservedWithoutProbe() {
  const calls = []
  const scheduleCalls = []
  const nextcloud = nextcloudOverrides(calls)
  const fake = makeHost({
    ...nextcloud,
    ...scheduleOverrides(scheduleCalls, 'nextcloud'),
  })
  const { state, unmount } = await mountPanel({ host: fake.host, view: 'schedule' })
  await flush()
  assert.equal(state.scheduleLegacyNextcloud.value, true)
  assert.equal(state.scheduleDestination.value, 'nextcloud')
  assert.deepEqual(nextcloud.ncCalls, [], 'the removed Nextcloud backup target is never probed')
  state.scheduleTime.value = '03:30'
  await state.saveSchedule()
  const saved = scheduleCalls
    .filter((call) => call.name === 'setBackupSchedule')
    .at(-1)?.input
  assert.equal(saved.destination, 'nextcloud')
  assert.equal(saved.local_time, '03:30')
  const source = fs.readFileSync(panelFile, 'utf8')
  assert.match(source, /backup-schedule-legacy-nextcloud/)
  assert.doesNotMatch(source, /backup-nextcloud-summary/)
  assert.doesNotMatch(source, /startNextcloud|backup-nextcloud-/)
  unmount()
  ok('a legacy Nextcloud schedule keeps its destination and credentials without a backup entry')
}

async function testPanelMountsNeverExposeNextcloudBackup() {
  const appSource = fs.readFileSync(path.join(d1Dir, 'App.vue'), 'utf8')
  const panelTags = appSource.match(/<BackupRestorePanel[\s\S]*?\/>/g) ?? []
  assert.equal(panelTags.length, 2, 'embedded and standalone panel mounts')
  for (const tag of panelTags) {
    assert.doesNotMatch(tag, /nextcloud/i)
  }
  ok('both panel mounts are free of the retired Nextcloud backup target')
}

async function testBackupVersionDatesUseChineseFormatter() {

  const source = fs.readFileSync(panelFile, 'utf8')
  const matches = source.match(/formatBackupDisplayDate\(version\.modifiedAt\)/g) ?? []
  assert.equal(
    matches.length,
    1,
    'the WebDAV version rows format their date',
  )
  assert.doesNotMatch(source, /\{\{\s*version\.modifiedAt\s*\}\}/)
  assert.match(source, /formatBackupDisplayDate\(preview(?:\.value\?\.|\.)createdAt\)/)
  assert.match(source, /formatBackupDisplayDate\(schedule\.last_success\)/)
  const { formatBackupDisplayDate } = await import('./backupMaintenance.ts')
  const rendered = formatBackupDisplayDate('Wed, 19 Nov 2026 12:00:00 GMT')
  assert.match(rendered, /月/)
  assert.match(rendered, /星期[一二三四五六日]/)
  assert.match(rendered, /^\d{4}年\d{1,2}月\d{1,2}日星期[一二三四五六日] \d{2}:\d{2}$/)
  ok('backup version and first-run preview dates keep Chinese month and weekday')
}

async function testSetupPreviewDatesAndPortableAiWarningAreHonest() {
  const fake = makeHost()
  const { state, emitted, unmount } = await mountPanel({
    mode: 'setup',
    host: fake.host,
  })
  fake.host.chooseRestoreSource = async () => ({
    ok: true,
    selection: {
      selectionId: 'selection-portable',
      displayName: 'kgm-backup-20261119T120000Z-' + 'b'.repeat(32) + '.kgmbackup',
      encrypted: true,
    },
  })
  await state.chooseRestoreSource()
  assert.equal(state.phase.value, 'password')
  state.password.value = 'portable-pw'
  await state.submitCredentials()
  const verify = lastStart(fake.calls, 'startRestoreVerify')
  fake.setStatus(
    status({
      requestId: verify.requestId,
      phase: 'preview',
      preview: {
        displayName: 'kgm-backup-20261119T120000Z-' + 'b'.repeat(32) + '.kgmbackup',
        createdAt: 'Wed, 19 Nov 2026 12:00:00 GMT',
        appVersion: '1.0.1',
        formatVersion: 1,
        dbRevision: 'rev',
        confirmationToken: 'confirm-portable',
        counts: { plans: 1, observations: 2, photos: 3 },
        credentialAvailability: 'needs_reentry',
        credentialPortable: true,
      },
    }),
  )
  await state.refreshStatus()
  assert.equal(state.phase.value, 'preview')
  // The first-run preview must not tell the teacher to re-enter a key that the
  // encrypted package will re-seal after the switch.
  assert.match(state.credentialLabel.value, /备份包含 AI 密钥/)
  assert.doesNotMatch(
    state.formatBackupDisplayDate(state.preview.value?.createdAt),
    /Wed|Nov/,
  )
  state.confirmChecked.value = true
  await state.confirmRestoreAction()
  const confirm = fake.calls.find((c) => c.name === 'confirmRestore')?.input
  fake.setStatus(
    status({
      requestId: confirm.requestId,
      generation: 2,
      phase: 'completed',
      reopened: true,
      warnings: ['ai_key_reseal_failed'],
    }),
  )
  await state.refreshStatus()
  assert.equal(state.phase.value, 'completed')
  assert.match(
    state.completionWarning.value,
    /AI 密钥无法在本机重新保存/,
    'a partial AI recovery is visible on the completion screen',
  )
  const completed = emitted.filter(([event]) => event === 'completed').at(-1)?.[1]
  assert.deepEqual(completed.warnings, ['ai_key_reseal_failed'])
  unmount()
  ok('first-run preview formats dates and reports partial AI recovery honestly')
}

async function testSectionSwitchKeepsUnsavedPanelInput() {
  const fake = makeHost()
  const { state, props, unmount } = await mountPanel({
    host: fake.host,
    view: 'local-restore',
  })
  fake.host.chooseRestoreSource = async () => ({
    ok: true,
    selection: {
      selectionId: 'selection-keep',
      displayName: '合成备份.kgmbackup',
      encrypted: true,
    },
  })
  await state.chooseRestoreSource()
  assert.equal(state.phase.value, 'password')
  state.password.value = '未提交的恢复密码'
  props.view = 'schedule'
  await flush()
  assert.equal(state.phase.value, 'password', 'the active phase is not reset')
  assert.equal(state.password.value, '未提交的恢复密码', 'typed input survives the section switch')
  props.view = 'local-restore'
  await flush()
  assert.equal(state.password.value, '未提交的恢复密码')
  const source = fs.readFileSync(panelFile, 'utf8')
  assert.match(source, /<template v-if="showTransferSection">/)
  assert.match(source, /v-if="showScheduleSection && props\.mode === 'settings'"/)
  const settings = fs.readFileSync(path.join(d1Dir, 'views', 'SettingsView.vue'), 'utf8')
  assert.match(settings, /settings-backup-nav/)
  assert.match(settings, /v-show="activeBackupSection !== 'todo'"/)
  assert.match(settings, /settings-backup-intro/)
  assert.match(settings, /settings-layout-backup/)
  assert.match(settings, /BACKUP_SECTIONS/)
  unmount()
  ok('backup tabs keep the mounted panel and unsaved input; layout uses one sidebar')
}

// ---------------------------------------------------------------------------
// WD1 batch 06-R1 read-only continuity status display
// ---------------------------------------------------------------------------

async function testContinuityPanelDisplayIsCompactConservativeAndLeakFree() {
  const longText = 'PANEL_LONG_SENTINEL_' + 'q'.repeat(16000)
  const sentinels = [
    'PANEL_DEVICE_SENTINEL',
    'PANEL_TARGET_SENTINEL',
    'PANEL_ACCOUNT_SENTINEL',
    'PANEL_PATH_SENTINEL',
    'PANEL_RAW_ERROR_SENTINEL',
    'PANEL_LONG_SENTINEL_',
  ]
  let current = continuityStatus({
    adopted_at: '2026-12-30T08:30:00Z',
    device_id: 'PANEL_DEVICE_SENTINEL',
    target: 'PANEL_TARGET_SENTINEL',
    account: 'PANEL_ACCOUNT_SENTINEL',
    path: 'C:/PANEL_PATH_SENTINEL',
    raw_error: 'PANEL_RAW_ERROR_SENTINEL ' + longText,
  })
  const fake = makeHost({
    getBackupContinuityStatus: async () => current,
  })
  const { state, unmount } = await mountPanel({ host: fake.host })
  await flush()
  assert.equal(state.continuityStatus.value.state, 'covered')
  assert.equal(state.continuityStatus.value.targetProofCurrent, true)
  const p = state.continuityPresentation.value
  assert.equal(p.tone, 'success')
  assert.equal(p.headline, '本机已保存内容已备份到此 WebDAV 目标')
  const facts = p.facts.join('\n')
  assert.match(facts, /本机保存位置：7；目标确认位置：7/)
  assert.match(facts, /最近确认上传：/)
  assert.match(facts, /可信采用：/)
  assert.match(facts, /本地备份成功：/)
  assert.match(facts, /自动计划成功：/)
  assert.match(state.continuityUnsavedNotice, /未保存输入不会进入备份/)
  assert.match(state.continuityUnsavedNotice, /未保存保护/)
  const compactBlock = [p.headline, p.detail, ...p.facts, state.continuityUnsavedNotice].join(' ')
  assert.ok(compactBlock.length < 280, `normal status block too long: ${compactBlock.length}`)
  assert.doesNotMatch(compactBlock, /同步|远端最新|当前 WebDAV 目标）|不等于本机上传成功|不代表已上传到 WebDAV/)
  const rendered = JSON.stringify({
    status: state.continuityStatus.value,
    presentation: p,
  })
  for (const sentinel of sentinels) {
    assert.equal(rendered.includes(sentinel), false, `sentinel leaked: ${sentinel}`)
  }
  const source = fs.readFileSync(panelFile, 'utf8')
  assert.match(source, /data-d1="backup-continuity"/)
  assert.match(source, /data-d1="backup-continuity-state"/)
  assert.match(source, /data-d1="backup-unsaved-notice"/)
  assert.match(source, /props\.mode !== 'setup'/)
  assert.doesNotMatch(source, /最近确认上传（当前 WebDAV 目标）|不等于本机上传成功|不代表当前 WebDAV 目标已覆盖/)

  const checkState = async (raw, check, label) => {
    current = raw
    await state.reloadContinuityStatus()
    await flush()
    const view = state.continuityStatus.value
    const shown = state.continuityPresentation.value
    assert.ok(shown, label)
    assert.notEqual(shown.tone, 'success', `${label}: no success tone`)
    assert.notEqual(shown.headline, '本机已保存内容已备份到当前 WebDAV 目标', label)
    const text = [shown.headline, shown.detail, ...shown.facts].join(' ')
    assert.equal(text.includes('已备份到'), false, `${label}: no covered claim`)
    assert.equal(text.includes('已覆盖'), false, `${label}: no covered phrase`)
    assert.doesNotMatch(text, /同步|远端最新/, label)
    const serialized = JSON.stringify({ view, shown })
    assert.equal(serialized.includes('PANEL_LONG_SENTINEL_'), false, label)
    assert.equal(serialized.includes('PANEL_RAW_ERROR_SENTINEL'), false, label)
    check(view, shown, text, shown.facts.join('\n'))
  }

  await checkState(
    continuityStatus({
      state: 'unconfigured',
      covered_change_seq: null,
      has_unuploaded_changes: true,
      confirmed_upload_at: '2026-12-31T12:04:59Z',
      last_local_backup_at: '2026-12-31T11:00:00Z',
      last_plan_success_at: '2026-12-31T02:00:00Z',
      reasons: ['CONTINUITY_TARGET_UNCONFIGURED', longText],
    }),
    (view, shown, text, factText) => {
      assert.equal(view.state, 'unconfigured')
      assert.equal(view.targetProofCurrent, false)
      assert.equal(view.confirmedUploadAt, null)
      assert.ok(view.historicalConfirmedUploadAt)
      assert.match(shown.headline, /尚未配置 WebDAV 目标/)
      assert.match(factText, /本机保存位置：7/)
      assert.match(factText, /此前记录：确认上传 /)
      assert.match(factText, /本地备份成功：/)
      assert.match(factText, /自动计划成功：/)
      assert.equal(factText.includes('最近确认上传'), false)
      assert.equal(factText.includes('目标确认位置'), false)
      assert.equal(text.includes('未上传'), false)
      assert.equal(text.includes('尚未上传'), false)
      assert.equal(serializedHas(text, ['CONTINUITY_TARGET_UNCONFIGURED']), false)
    },
    'unconfigured keeps history separate and does not repeat unuploaded',
  )

  await checkState(
    continuityStatus({
      state: 'unknown',
      covered_change_seq: null,
      has_unuploaded_changes: true,
      confirmed_upload_at: '2026-12-31T12:04:59Z',
      reasons: ['CONTINUITY_TARGET_UNVERIFIED'],
    }),
    (view, shown, text, factText) => {
      assert.equal(view.state, 'unknown')
      assert.equal(view.targetProofCurrent, false)
      assert.equal(view.coveredChangeSeq, null)
      assert.equal(view.confirmedUploadAt, null)
      assert.match(shown.headline, /待核对/)
      assert.match(shown.detail, /目标尚未核对/)
      assert.match(factText, /此前记录：确认上传 /)
      assert.equal(factText.includes('最近确认上传'), false)
      assert.equal(factText.includes('目标确认位置'), false)
      assert.equal(text.includes('未上传'), false)
    },
    'unreadable target does not attribute old time to current target',
  )

  await checkState(
    continuityStatus({
      state: 'covered',
      config_pending: true,
      covered_change_seq: 7,
      confirmed_upload_at: '2026-12-31T12:07:00Z',
    }),
    (view, shown, text, factText) => {
      assert.equal(view.state, 'config_pending')
      assert.equal(view.targetProofCurrent, false)
      assert.equal(view.coveredChangeSeq, null)
      assert.equal(view.confirmedUploadAt, null)
      assert.match(shown.headline, /配置保存尚未确认/)
      assert.match(factText, /此前记录：确认上传 /)
      assert.equal(factText.includes('目标确认位置'), false)
    },
    'config pending isolates old target proof',
  )

  await checkState(
    continuityStatus({
      state: 'restore_pending',
      restore_pending: true,
      covered_change_seq: null,
      has_unuploaded_changes: null,
      confirmed_upload_at: null,
    }),
    (view, shown, text, factText) => {
      assert.equal(view.state, 'restore_pending')
      assert.equal(view.targetProofCurrent, false)
      assert.match(shown.headline, /恢复尚未确认完成/)
      assert.equal(factText.includes('目标确认位置'), false)
    },
    'restore pending is conservative',
  )

  await checkState(
    continuityStatus({
      confirmed_upload_at: null,
      adopted_at: null,
    }),
    (view, shown, text, factText) => {
      assert.equal(view.state, 'unknown')
      assert.equal(view.targetProofCurrent, false)
      assert.equal(view.coveredChangeSeq, null)
      assert.match(shown.headline, /待核对/)
      assert.match(shown.detail, /缺少有效的确认时间/)
    },
    'missing proof time cannot show success',
  )

  await checkState(
    continuityStatus({
      error: {
        code: 'CONTINUITY_LEDGER_UNAVAILABLE',
        message: longText,
      },
    }),
    (view, shown, text, factText) => {
      assert.equal(view.state, 'ledger_unavailable')
      assert.equal(view.targetProofCurrent, false)
      assert.equal(view.coveredChangeSeq, null)
      assert.match(shown.headline, /覆盖记录不可读/)
      assert.match(factText, /此前记录：确认上传 /)
    },
    'error object prevents success and drops sentinel message',
  )

  await checkState(
    continuityStatus({ reasons: ['CONTINUITY_LEDGER_CORRUPT', longText] }),
    (view, shown, text, factText) => {
      assert.equal(view.state, 'ledger_corrupt')
      assert.equal(view.targetProofCurrent, false)
      assert.equal(view.coveredChangeSeq, null)
      assert.match(shown.headline, /覆盖记录损坏/)
    },
    'corrupt reason prevents success',
  )

  await checkState(
    continuityStatus({
      local_change_seq: 6,
      covered_change_seq: 8,
    }),
    (view, shown, text, factText) => {
      assert.equal(view.targetProofCurrent, false)
      assert.equal(view.coveredChangeSeq, null)
      assert.equal(view.localChangeSeq, 6)
      assert.match(shown.detail, /不一致/)
      assert.match(factText, /本机保存位置：6/)
      assert.equal(factText.includes('目标确认位置'), false)
      assert.equal(factText.includes('确认位置：8'), false)
    },
    'K greater than local is not shown as confirmed',
  )

  await checkState(
    continuityStatus({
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
    (view, shown, text, factText) => {
      assert.equal(view.state, 'unknown')
      assert.equal(view.targetProofCurrent, true)
      assert.equal(view.coveredChangeSeq, 6)
      assert.match(shown.headline, /待核对/)
      assert.match(shown.detail, /有已保存修改未获确认/)
      assert.match(shown.detail, /上传结果待核对/)
      assert.match(factText, /本机保存位置：7；目标确认位置：6/)
      assert.match(factText, /最近确认上传：/)
      assert.match(factText, /仅确认文件大小/)
      assert.equal(text.includes('未上传'), false)
      assert.equal(text.includes('尚未上传'), false)
      assert.equal(serializedHas(text, ['BACKUP_UPLOAD_SIZE_ONLY']), false)
    },
    'size-only pending does not assert definitely unuploaded',
  )

  await checkState(
    continuityStatus({
      state: longText,
      confirmed_upload_at: longText,
      last_failure: { at: longText, code: longText },
      reasons: [longText],
    }),
    (view, shown, text, factText) => {
      assert.equal(view.state, 'unknown')
      assert.equal(view.targetProofCurrent, false)
      assert.equal(view.coveredChangeSeq, null)
      assert.equal(view.confirmedUploadAt, null)
      assert.match(shown.headline, /待核对/)
    },
    'long malicious raw fields are dropped',
  )
  unmount()
  ok('panel continuity display is compact, conservative, attributable and leak-free')
}

function serializedHas(text, needles) {
  return needles.some((needle) => text.includes(needle))
}

async function testContinuityPanelLateResponsesAndReadFailureHistory() {
  const pending = []
  const fake = makeHost({
    getBackupContinuityStatus: () => {
      const item = deferred()
      pending.push(item)
      return item.promise
    },
  })
  const { state, props, unmount } = await mountPanel({ host: fake.host })
  assert.equal(pending.length, 1)
  pending[0].resolve(
    continuityStatus({
      confirmed_upload_at: '2026-12-31T12:00:00Z',
      last_local_backup_at: '2026-12-31T11:00:00Z',
      last_plan_success_at: '2026-12-31T02:00:00Z',
    }),
  )
  await flush()
  assert.equal(state.continuityStatus.value.state, 'covered')

  // Overlapping reloads: later invalidated read wins; earlier covered reply is ignored.
  const second = state.reloadContinuityStatus()
  const third = state.reloadContinuityStatus({ invalidate: true })
  assert.equal(pending.length, 3)
  assert.equal(state.continuityStatus.value, null)
  pending[2].resolve(
    continuityStatus({
      state: 'unuploaded',
      local_change_seq: 8,
      covered_change_seq: 7,
      has_unuploaded_changes: true,
    }),
  )
  await third
  await flush()
  assert.equal(state.continuityStatus.value.state, 'unuploaded')
  assert.equal(state.continuityPresentation.value.headline, '有已保存修改未获确认')
  pending[1].resolve(continuityStatus())
  await second
  await flush()
  assert.equal(state.continuityStatus.value.state, 'unuploaded')

  // A failed refresh keeps only explicitly historical facts and current pending.
  const failed = state.reloadContinuityStatus()
  pending[3].reject(new Error('PANEL_RAW_TRANSPORT_SENTINEL'))
  await failed
  await flush()
  assert.equal(state.continuityReadFailed.value, true)
  const failedView = state.continuityPresentation.value
  assert.equal(failedView.tone, 'warning')
  assert.equal(failedView.headline, '状态读取失败，当前待核对')
  const failedText = [failedView.headline, failedView.detail, ...failedView.facts].join(' ')
  assert.equal(failedText.includes('已备份到'), false)
  assert.equal(failedText.includes('已覆盖'), false)
  assert.equal(failedText.includes('目标确认位置'), false)
  assert.equal(failedText.includes('本机保存位置'), false)
  assert.match(failedView.facts.join('\n'), /^上次读取：/)
  assert.match(failedView.facts.join('\n'), /确认上传 /)
  assert.equal(failedText.includes('PANEL_RAW_TRANSPORT_SENTINEL'), false)

  // A later successful refresh clears the failure state.
  {
    const next = state.reloadContinuityStatus()
    pending[4].resolve(
      continuityStatus({
        state: 'uncovered',
        local_change_seq: 8,
        covered_change_seq: null,
        has_unuploaded_changes: true,
        confirmed_upload_at: null,
        adopted_at: null,
        last_local_backup_at: null,
        last_plan_success_at: null,
        reasons: [],
      }),
    )
    await next
    await flush()
  }
  assert.equal(state.continuityReadFailed.value, false)
  assert.equal(state.continuityPresentation.value.headline, '当前 WebDAV 目标尚无确认覆盖')

  // Invalidating for another target then failing must not reuse the old target.
  const failedAfterInvalidate = state.reloadContinuityStatus({ invalidate: true })
  pending[5].reject(new Error('offline'))
  await failedAfterInvalidate
  await flush()
  assert.equal(state.continuityReadFailed.value, true)
  assert.equal(state.continuityStatus.value.state, 'unavailable')
  const invalidText = [
    state.continuityPresentation.value.headline,
    state.continuityPresentation.value.detail,
    ...state.continuityPresentation.value.facts,
  ].join(' ')
  assert.equal(invalidText.includes('此前记录'), false)
  assert.equal(invalidText.includes('目标确认位置'), false)
  assert.equal(invalidText.includes('已备份到'), false)

  // Closing/reopening/unmount ignores late results.
  const closing = state.reloadContinuityStatus()
  const closingIndex = pending.length - 1
  props.open = false
  await flush()
  assert.equal(state.continuityStatus.value, null)
  pending[closingIndex].resolve(continuityStatus())
  await closing
  await flush()
  assert.equal(state.continuityStatus.value, null)
  props.open = true
  await flush()
  const reopenIndex = pending.length - 1
  assert.ok(reopenIndex > closingIndex)
  unmount()
  pending[reopenIndex].resolve(continuityStatus())
  await flush()
  assert.equal(state.continuityStatus.value, null)
  ok('late/out-of-order continuity results are guarded; refresh failure keeps history only, not green/K')
}

async function testContinuityPanelViewSwitchAndFailAfterCovered() {
  // Good covered read, then switching page triggers a failing read: the current
  // display must become pending (not green/covered) while old facts are history.
  let reads = 0
  const fake = makeHost({
    getBackupContinuityStatus: async () => {
      reads += 1
      if (reads === 1) {
        return continuityStatus({
          confirmed_upload_at: '2026-12-31T12:07:00Z',
          last_local_backup_at: '2026-12-31T12:06:00Z',
          last_plan_success_at: '2026-12-31T12:07:05Z',
        })
      }
      throw new Error('PANEL_FAIL_AFTER_COVERED')
    },
  })
  const { state, props, unmount } = await mountPanel({
    host: fake.host,
    view: 'webdav-backup',
  })
  await flush()
  assert.equal(reads, 1)
  assert.equal(state.continuityPresentation.value.tone, 'success')
  props.view = 'schedule'
  await flush()
  assert.equal(reads, 2)
  assert.equal(state.continuityReadFailed.value, true)
  const failed = state.continuityPresentation.value
  assert.equal(failed.tone, 'warning')
  assert.notEqual(failed.headline, '本机已保存内容已备份到此 WebDAV 目标')
  const text = [failed.headline, failed.detail, ...failed.facts].join(' ')
  assert.equal(text.includes('已备份到'), false)
  assert.equal(text.includes('已覆盖'), false)
  assert.equal(text.includes('目标确认位置'), false)
  assert.equal(text.includes('PANEL_FAIL_AFTER_COVERED'), false)
  assert.match(failed.facts.join('\n'), /^上次读取：/)
  unmount()

  // Switching page with a late old reply: old answer cannot overwrite newer one.
  const pending = []
  const lateFake = makeHost({
    getBackupContinuityStatus: () => {
      const item = deferred()
      pending.push(item)
      return item.promise
    },
  })
  const mounted = await mountPanel({
    host: lateFake.host,
    view: 'webdav-backup',
  })
  mounted.props.view = 'local-backup'
  await flush()
  assert.equal(pending.length, 2)
  pending[1].resolve(
    continuityStatus({
      state: 'unuploaded',
      local_change_seq: 8,
      covered_change_seq: 7,
      has_unuploaded_changes: true,
    }),
  )
  await flush()
  assert.equal(mounted.state.continuityStatus.value.state, 'unuploaded')
  pending[0].resolve(continuityStatus())
  await flush()
  assert.equal(mounted.state.continuityStatus.value.state, 'unuploaded')
  assert.equal(mounted.state.continuityReadFailed.value, false)
  mounted.unmount()
  ok('page switch invalidates late replies and failed refresh never keeps old green/covered')
}

async function testContinuityFailedStateStaysPendingUntilLatestSuccess() {
  const pending = []
  let calls = 0
  const fake = makeHost({
    getBackupContinuityStatus: () => {
      calls += 1
      if (calls === 1) {
        return Promise.resolve(
          continuityStatus({
            confirmed_upload_at: '2026-12-31T12:07:00Z',
            last_local_backup_at: '2026-12-31T12:06:00Z',
            last_plan_success_at: '2026-12-31T12:07:05Z',
          }),
        )
      }
      if (calls === 2) return Promise.reject(new Error('PANEL_REFRESH_FAIL_1'))
      if (calls === 3) {
        const item = deferred()
        pending.push(item)
        return item.promise
      }
      if (calls === 4) return Promise.reject(new Error('PANEL_REFRESH_FAIL_2'))
      const item = deferred()
      pending.push(item)
      return item.promise
    },
  })
  const { state, props, unmount } = await mountPanel({
    host: fake.host,
    view: 'webdav-backup',
  })
  await flush()
  assert.equal(calls, 1)
  assert.equal(state.continuityPresentation.value.tone, 'success')

  // First actual page switch fails: current display must be pending, not green.
  props.view = 'schedule'
  await flush()
  assert.equal(calls, 2)
  assert.equal(state.continuityReadFailed.value, true)
  assert.equal(state.continuityPresentation.value.headline, '状态读取失败，当前待核对')
  assert.notEqual(state.continuityPresentation.value.tone, 'success')

  // Next page switch starts a new pending request: failed state must remain
  // pending (not clear at request start) until a latest success answers.
  props.view = 'local-backup'
  await flush()
  assert.equal(calls, 3)
  assert.equal(state.continuityLoading.value, true)
  assert.equal(state.continuityReadFailed.value, true)
  const pendingView = state.continuityPresentation.value
  assert.equal(pendingView.tone, 'warning')
  assert.equal(pendingView.headline, '状态读取失败，当前待核对')
  const pendingText = [pendingView.headline, pendingView.detail, ...pendingView.facts].join(' ')
  assert.equal(pendingText.includes('已备份到'), false)
  assert.equal(pendingText.includes('已覆盖'), false)
  assert.equal(pendingText.includes('目标确认位置'), false)
  assert.match(pendingView.facts.join('\n'), /^上次读取：/)

  // Consecutive failure on another page switch stays pending too.
  props.view = 'webdav-backup'
  await flush()
  assert.equal(calls, 4)
  assert.equal(state.continuityReadFailed.value, true)
  assert.equal(state.continuityPresentation.value.headline, '状态读取失败，当前待核对')
  assert.notEqual(state.continuityPresentation.value.tone, 'success')

  // A stale response from the earlier pending request cannot clear the failed
  // state or resurrect old green/covered facts.
  pending[0].resolve(continuityStatus())
  await flush()
  assert.equal(state.continuityReadFailed.value, true)
  assert.equal(state.continuityPresentation.value.headline, '状态读取失败，当前待核对')
  assert.notEqual(state.continuityPresentation.value.tone, 'success')
  assert.equal(
    state.continuityPresentation.value.facts.join('\n').includes('目标确认位置'),
    false,
  )

  // The latest applicable request is still pending: keep failed state.
  props.view = 'local-restore'
  await flush()
  assert.equal(calls, 5)
  assert.equal(state.continuityReadFailed.value, true)
  assert.equal(state.continuityPresentation.value.headline, '状态读取失败，当前待核对')

  // Only the latest success clears the failed state and shows current result.
  pending[1].resolve(
    continuityStatus({
      confirmed_upload_at: '2026-12-31T12:07:00Z',
    }),
  )
  await flush()
  assert.equal(state.continuityReadFailed.value, false)
  assert.equal(state.continuityPresentation.value.tone, 'success')
  assert.equal(
    state.continuityPresentation.value.headline,
    '本机已保存内容已备份到此 WebDAV 目标',
  )
  unmount()
  ok('failed refresh stays pending across page switches/requests until latest success')
}

async function testContinuityPanelReloadsOnConfigAndCompletion() {
  const pending = []
  const fake = makeHost({
    getBackupContinuityStatus: () => {
      const item = deferred()
      pending.push(item)
      return item.promise
    },
  })
  const { state, unmount } = await mountPanel({ host: fake.host })
  assert.equal(pending.length, 1)
  pending[0].resolve(continuityStatus())
  await flush()
  assert.equal(state.continuityStatus.value.state, 'covered')
  state.webdavUrl.value = 'https://dav.example/backup/'
  state.webdavUsername.value = 'teacher'
  state.webdavPassword.value = 'secret'
  await state.saveWebdavConfigAction()
  await flush()
  assert.equal(pending.length, 2, 'config save triggers a fresh status read')
  assert.equal(state.continuityStatus.value, null, 'old target status is invalidated')
  pending[1].reject(new Error('offline'))
  await flush()
  assert.equal(state.continuityReadFailed.value, true)
  assert.equal(state.continuityStatus.value.state, 'unavailable')
  assert.equal(state.continuityPresentation.value.tone, 'warning')
  assert.equal(
    [state.continuityPresentation.value.headline, ...state.continuityPresentation.value.facts]
      .join(' ')
      .includes('已备份到'),
    false,
  )
  assert.equal(state.continuityPresentation.value.facts.length, 0)
  unmount()

  let reads = 0
  const fake2 = makeHost({
    getBackupContinuityStatus: async () => {
      reads += 1
      return reads === 1
        ? continuityStatus()
        : continuityStatus({
            state: 'uncovered',
            covered_change_seq: null,
            has_unuploaded_changes: true,
            confirmed_upload_at: null,
            reasons: [],
          })
    },
  })
  const mounted = await mountPanel({ host: fake2.host })
  await flush()
  assert.equal(reads, 1)
  assert.equal(mounted.state.continuityStatus.value.state, 'covered')
  mounted.state.kind.value = 'restore'
  mounted.state.phase.value = 'reopening'
  mounted.state.operation.value = {
    requestId: 'restore-done',
    operationId: 'restore-op',
    generation: 1,
  }
  mounted.state.complete(
    status({
      kind: 'restore',
      phase: 'completed',
      reopened: true,
      requestId: 'restore-done',
    }),
  )
  await flush()
  assert.equal(reads, 2, 'restore completion reloads status')
  assert.equal(mounted.state.continuityStatus.value.state, 'uncovered')

  mounted.state.kind.value = 'backup'
  mounted.state.phase.value = 'creating'
  mounted.state.operation.value = {
    requestId: 'backup-done',
    operationId: 'backup-op',
    generation: 1,
  }
  mounted.state.complete(
    status({
      kind: 'backup',
      phase: 'completed',
      requestId: 'backup-done',
      operationId: 'backup-op',
    }),
  )
  await flush()
  assert.equal(reads, 3, 'backup completion reloads status')
  mounted.unmount()
  ok('continuity status reloads on open, target/config change and completed operations')
}

async function testContinuityPanelModesViewsSetupAndOldHost() {
  let readCount = 0
  const fake = makeHost({
    getBackupContinuityStatus: async () => {
      readCount += 1
      return continuityStatus({
        state: 'uncovered',
        covered_change_seq: null,
        has_unuploaded_changes: true,
        confirmed_upload_at: null,
        reasons: [],
      })
    },
  })
  const { state, props, unmount } = await mountPanel({
    host: fake.host,
    view: 'local-backup',
  })
  await flush()
  assert.equal(readCount, 1)
  assert.equal(state.continuityPresentation.value.headline, '当前 WebDAV 目标尚无确认覆盖')
  assert.equal(state.busy.value, false)
  for (const view of ['local-restore', 'webdav-backup', 'webdav-restore', 'schedule']) {
    props.view = view
    await flush()
    assert.equal(state.continuityPresentation.value.headline, '当前 WebDAV 目标尚无确认覆盖', view)
  }
  assert.equal(readCount, 5)
  assert.equal(
    fake.calls.filter((call) =>
      ['startBackup', 'startRestoreVerify', 'confirmRestore', 'queryMaintenance', 'cancelMaintenance'].includes(call.name),
    ).length,
    0,
  )
  assert.equal(
    fake.webdavCalls.filter((call) => call.name !== 'getWebdavConfig').length,
    0,
  )

  const embeddedHarness = new Harness()
  const embedded = embeddedHarness.mount({
    embedded: true,
    host: makeHost({
      getBackupContinuityStatus: async () => continuityStatus(),
    }).host,
  })
  await flush()
  assert.equal(embedded.state.continuityStatus.value.state, 'covered')
  assert.equal(embedded.state.busy.value, false)
  assert.equal(embedded.state.blocking.value, false)
  assert.equal(embeddedHarness.events('blocking').at(-1), false)
  embedded.unmount()
  unmount()

  // Initial setup mode does not read or render a whole history block; its
  // original restore flow remains available.
  let setupReads = 0
  const setupFake = makeHost({
    getBackupContinuityStatus: async () => {
      setupReads += 1
      return continuityStatus()
    },
    chooseRestoreSource: async () => ({
      ok: true,
      selection: {
        selectionId: 'setup-sel',
        displayName: 'backup.kgmbackup',
        encrypted: false,
      },
    }),
  })
  const setup = await mountPanel({ mode: 'setup', host: setupFake.host })
  await flush()
  assert.equal(setupReads, 0, 'setup mode skips continuity read')
  assert.equal(setup.state.continuityStatus.value, null)
  assert.equal(setup.state.continuityPresentation.value, null)
  assert.equal(setup.state.canStartBackup.value, false)
  assert.equal(setup.state.canStartRestore.value, true)
  await setup.state.chooseRestoreSource()
  assert.equal(setup.state.phase.value, 'verifying')
  assert.equal(
    setupFake.calls.filter((call) => call.name === 'startRestoreVerify').length,
    1,
  )
  setup.unmount()

  // Old host without the read bridge degrades conservatively and keeps restore.
  const oldFake = makeHost({
    chooseRestoreSource: async () => ({
      ok: true,
      selection: {
        selectionId: 'sel-old',
        displayName: 'backup.kgmbackup',
        encrypted: false,
      },
    }),
  })
  const old = await mountPanel({ host: oldFake.host })
  await flush()
  assert.equal(old.state.continuityPresentation.value.tone, 'info')
  assert.match(old.state.continuityPresentation.value.headline, /无法读取备份状态/)
  await old.state.chooseRestoreSource()
  assert.equal(old.state.phase.value, 'verifying')
  assert.equal(
    oldFake.calls.filter((call) => call.name === 'startRestoreVerify').length,
    1,
  )
  old.unmount()
  ok('continuity display works in settings views; setup skips history and old hosts keep flows')
}

async function testWorkbenchPanelSharesStatusAndEmitsRefreshOnTargetChange() {
  let legacyReads = 0
  const fake = makeHost({
    getBackupContinuityStatus: async () => {
      legacyReads += 1
      return continuityStatus()
    },
  })
  const { state, props, emitted, unmount } = await mountPanel({
    host: fake.host,
    showWorkbenchStatus: true,
    workbenchView: null,
    workbenchUnsavedInput: true,
  })
  await flush()
  assert.equal(legacyReads, 0, 'hidden WD1 status is never requested')
  props.view = 'local-backup'
  await flush()
  assert.equal(legacyReads, 0, 'view switch never requests hidden WD1 status')
  state.openWebdavConfig()
  state.webdavUrl.value = 'https://dav.example/backup/'
  state.webdavUsername.value = 'teacher'
  state.webdavPassword.value = 'secret'
  await state.saveWebdavConfigAction()
  await flush()
  assert.equal(state.webdavNotice.value, 'WebDAV 已连接并保存到本机')
  assert.equal(legacyReads, 0, 'config save refreshes only the shared workbench view')
  assert.ok(emitted.some(([name]) => name === 'workbench-invalidated'))
  assert.ok(emitted.some(([name]) => name === 'workbench-refresh'))
  // Existing manual backup entry opens its explicit password/plaintext choice.
  props.view = 'all'
  await flush()
  state.onWorkbenchManualBackup()
  assert.equal(state.phase.value, 'password')
  assert.equal(state.backupTargetKind.value, 'webdav')
  state.cancel()
  await flush()
  state.onWorkbenchOpenSettings()
  assert.equal(state.webdavView.value, 'config')
  assert.equal(state.webdavNotice.value, '')

  // While an operation is not idle the manual/settings entries show a clear
  // disabled reason and never silently drop a programmatic reaction.
  state.phase.value = 'creating'
  await flush()
  assert.match(state.workbenchPanelLockReason.value, /进行中/)
  const phaseBefore = state.phase.value
  state.onWorkbenchManualBackup()
  assert.equal(state.phase.value, phaseBefore)
  assert.match(state.workbenchActionError.value, /进行中/)
  state.phase.value = 'idle'
  await flush()
  unmount()
  ok('backup panel shares workbench props/events, skips hidden WD1 reads and explains blocked actions')
}

async function testRestoreHandoffAndRecoveryBlockedEvents() {
  // Restored+reopened: hand off to the parent once; no panel-owned workbench refresh.
  {
    const fake = makeHost()
    const { state, emitted, unmount } = await mountPanel({
      host: fake.host,
      view: 'local-restore',
    })
    state.kind.value = 'restore'
    state.operation.value = {
      requestId: 'req-1',
      operationId: 'restore-op',
      generation: 1,
    }
    fake.setStatus(
      status({
        requestId: 'req-1',
        operationId: 'restore-op',
        generation: 1,
        kind: 'restore',
        phase: 'completed',
        reopened: true,
        warnings: ['receipt_archive_pending'],
      }),
    )
    await state.refreshStatus()
    assert.equal(state.phase.value, 'completed')
    assert.equal(state.restoreOutcome.value, 'restored_pending')
    const completed = emitted.filter(([event]) => event === 'completed')
    assert.equal(completed.length, 1)
    assert.equal(completed[0][1].reopened, true)
    const recovered = emitted.filter(([event]) => event === 'recovered')
    assert.equal(recovered.length, 1)
    assert.equal(recovered[0][1], true)
    assert.equal(recovered[0][2], 'restore-op:1')
    assert.equal(
      emitted.some(
        ([event]) =>
          event === 'workbench-invalidated' || event === 'workbench-refresh',
      ),
      false,
      'restore handoff leaves workbench refresh to the parent',
    )
    assert.equal(
      emitted.filter(([event]) => event === 'recovery-blocked').length,
      0,
    )
    assert.equal(state.canClose.value, true)
    state.close()
    assert.deepEqual(emitted.filter(([event]) => event === 'update:open').at(-1), [
      'update:open',
      false,
    ])
    assert.equal(state.phase.value, 'idle')
    unmount()
  }

  // A completed status whose reopened flag is missing/false is also installed
  // but unconfirmed and must isolate old identity without being called success.
  {
    const fake = makeHost()
    const { state, emitted, unmount } = await mountPanel({
      host: fake.host,
      view: 'local-restore',
    })
    state.kind.value = 'restore'
    state.operation.value = {
      requestId: 'req-closed',
      operationId: 'restore-op',
      generation: 2,
    }
    fake.setStatus(
      status({
        requestId: 'req-closed',
        operationId: 'restore-op',
        generation: 2,
        kind: 'restore',
        phase: 'completed',
        reopened: false,
      }),
    )
    await state.refreshStatus()
    assert.equal(state.phase.value, 'error')
    assert.equal(state.error.value?.code, 'REOPEN_FAILED')
    assert.equal(state.error.value?.committed, true)
    const blocked = emitted.filter(([event]) => event === 'recovery-blocked')
    assert.equal(blocked.length, 1)
    assert.equal(blocked[0][1], false)
    assert.equal(blocked[0][2], 'REOPEN_FAILED')
    assert.equal(blocked[0][3], 'restore-op:2')
    assert.equal(
      emitted.some(
        ([event]) =>
          event === 'recovered' ||
          event === 'completed' ||
          event === 'workbench-refresh',
      ),
      false,
    )
    assert.equal(state.canClose.value, true)
    unmount()
  }

  // Backup completion keeps the existing panel refresh behavior.
  {
    const fake = makeHost()
    const { state, emitted, unmount } = await mountPanel({ host: fake.host })
    state.kind.value = 'backup'
    state.operation.value = {
      requestId: 'req-b',
      operationId: 'backup-op',
      generation: 1,
    }
    fake.setStatus(
      status({
        requestId: 'req-b',
        operationId: 'backup-op',
        generation: 1,
        kind: 'backup',
        phase: 'completed',
      }),
    )
    await state.refreshStatus()
    await flush()
    assert.equal(state.phase.value, 'completed')
    assert.equal(
      emitted.filter(([event]) => event === 'completed').length,
      1,
    )
    assert.equal(
      emitted.filter(([event]) => event === 'recovered').length,
      0,
    )
    assert.equal(
      emitted.filter(([event]) => event === 'workbench-refresh').length,
      1,
    )
    unmount()
  }

  // Installed committed errors that did NOT reopen must block the old identity.
  for (const [code, pending] of [
    ['REOPEN_FAILED', false],
    ['CONTINUITY_COMMIT_PENDING', true],
  ]) {
    const fake = makeHost()
    const { state, emitted, unmount } = await mountPanel({
      host: fake.host,
      view: 'local-restore',
    })
    state.kind.value = 'restore'
    state.operation.value = {
      requestId: 'req-1',
      operationId: 'restore-op',
      generation: 3,
    }
    fake.setStatus(
      status({
        requestId: 'req-1',
        operationId: 'restore-op',
        generation: 3,
        kind: 'restore',
        phase: 'error',
        error: {
          code,
          message: 'host raw detail',
          committed: true,
          nextAction: 'restart_app',
        },
      }),
    )
    await state.refreshStatus()
    assert.equal(state.phase.value, 'error')
    const blocked = emitted.filter(([event]) => event === 'recovery-blocked')
    assert.equal(blocked.length, 1, `${code} emits one blocked handoff`)
    assert.equal(blocked[0][1], pending, `${code} pending marker`)
    assert.equal(blocked[0][2], code)
    assert.equal(blocked[0][3], 'restore-op:3')
    assert.equal(
      emitted.some(
        ([event]) => event === 'recovered' || event === 'completed',
      ),
      false,
      `${code} is not reported as normal success/recovered`,
    )
    assert.equal(state.canClose.value, true)
    state.close()
    assert.deepEqual(emitted.filter(([event]) => event === 'update:open').at(-1), [
      'update:open',
      false,
    ])
    assert.equal(state.phase.value, 'idle')
    unmount()
  }

  // Uninstalled failures and cancellation preserve the old identity: no handoff.
  for (const terminal of [
    status({
      requestId: 'req-1',
      operationId: 'restore-op',
      generation: 1,
      kind: 'restore',
      phase: 'error',
      error: {
        code: 'RESTORE_FAILED',
        message: '未安装失败',
        committed: false,
        nextAction: 'retry',
      },
    }),
    status({
      requestId: 'req-1',
      operationId: 'restore-op',
      generation: 1,
      kind: 'restore',
      phase: 'cancelled',
    }),
  ]) {
    const fake = makeHost()
    const { state, emitted, unmount } = await mountPanel({
      host: fake.host,
      view: 'local-restore',
    })
    state.kind.value = 'restore'
    state.operation.value = {
      requestId: 'req-1',
      operationId: 'restore-op',
      generation: 1,
    }
    fake.setStatus(terminal)
    await state.refreshStatus()
    assert.equal(
      emitted.some(
        ([event]) =>
          event === 'recovery-blocked' ||
          event === 'recovered' ||
          event === 'completed',
      ),
      false,
      'no recovery handoff for an uninstalled failure or cancellation',
    )
    assert.equal(state.canClose.value, true)
    unmount()
  }
}

async function main() {
  const tests = [
    testSetupOnlyOffersRestoreAndCancelLeavesIdle,
    testBackupPasswordChoiceNeverDowngrades,
    testRestorePasswordCancelLeavesIdle,
    testSelectingCancelIgnoresLateSelection,
    testOldCancelReplyCannotCancelNewOperation,
    testIrreversiblePhaseDoesNotRegress,
    testForeignConfirmationReplyIsQueriedNotAdopted,
    testBackupPasswordIsTransient,
    testWrongPasswordCanRetryWithNewRequest,
    testRestorePreviewConfirmAndReopen,
    testPreviewCanBeCancelled,
    testStartLostReplyQueriesSameRequestOnly,
    testPendingStartRejectsWrongRequestAndOldStatus,
    testOldOperationGenerationRepliesAreIgnored,
    testSwitchingCancelWaitsForTerminalState,
    testReopenFailIsCommittedNotUnchanged,
    testBusyDoesNotDisableOwnCancel,
    testEmbeddedIdleUnblocksShellWhileOperationsAndStandaloneStillBlock,
    testUnmountIgnoresLateStartReply,
    testProtectionTextIsPlainAndNoVHtml,
    testNativeSelectionCancelIsNotFailure,
    testWebdavWrongPasswordKeepsConfigFormAndShowsError,
    testWebdavEmptyVersionListIsUnderstandable,
    testWebdavDownloadHandoffWrongPasswordRetryAndCancel,
    testWebdavPlaintextDownloadShowsHintAndVerifiesDirectly,
    testWebdavBackupOffersPasswordOrAcknowledgedPlaintext,
    testSetupModeCanRestoreFromWebdav,
    testWebdavTemplateAlertsVisibleOutsideBranches,
    testUnmountClearsWebdavPasswordAndReleasesSelection,
    testAutomaticScheduleAndFullOnlyManualBridge,
    testOperationTabsSeparateBackupAndRestore,
    testLegacyNextcloudScheduleIsPreservedWithoutProbe,
    testPanelMountsNeverExposeNextcloudBackup,
    testBackupVersionDatesUseChineseFormatter,
    testSetupPreviewDatesAndPortableAiWarningAreHonest,
    testSectionSwitchKeepsUnsavedPanelInput,
    testContinuityPanelDisplayIsCompactConservativeAndLeakFree,
    testContinuityPanelLateResponsesAndReadFailureHistory,
    testContinuityPanelViewSwitchAndFailAfterCovered,
    testContinuityFailedStateStaysPendingUntilLatestSuccess,
    testContinuityPanelReloadsOnConfigAndCompletion,
    testContinuityPanelModesViewsSetupAndOldHost,
    testWorkbenchPanelSharesStatusAndEmitsRefreshOnTargetChange,
    testRestoreHandoffAndRecoveryBlockedEvents,
  ]
  for (const test of tests) {
    await test()
  }
  console.log(`\n${passed} passed`)
}

main().catch((error) => {
  console.error(error)
  // A failed test may leave the panel's poll timer self-scheduling; exit
  // now so the runner reports the failure instead of hanging the process.
  process.exit(1)
})
