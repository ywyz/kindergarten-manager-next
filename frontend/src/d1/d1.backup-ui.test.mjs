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

async function testBackupModeAndAutomaticScheduleBridge() {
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

  // Manual backup mode reaches both native starts without changing old fields.
  state.backupMode.value = 'incremental'
  await state.chooseBackupTarget()
  state.passwordChoice.value = 'plaintext'
  state.plaintextAcknowledged.value = true
  await state.startBackup()
  assert.equal(lastStart(fake.calls, 'startBackup')?.backupMode, 'incremental')
  unmount()
  ok('automatic schedule and incremental manual backup use the documented bridge fields')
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

async function testNextcloudInstalledDefaultKeepsExistingBehaviour() {
  const calls = []
  const scheduleCalls = []
  const nextcloud = nextcloudOverrides(calls)
  const fake = makeHost({
    ...nextcloud,
    ...scheduleOverrides(scheduleCalls),
  })
  const { state, unmount } = await mountPanel({ host: fake.host })
  await flush()
  assert.equal(
    state.nextcloudAvailable.value,
    true,
    'omitting the new prop keeps the historical Nextcloud target',
  )
  assert.ok(nextcloud.ncCalls.includes('get'), 'default mount probes Nextcloud config')
  await state.openNextcloudVersions()
  assert.ok(nextcloud.ncCalls.includes('list'))
  assert.equal(state.nextcloudVersions.value.length, 1)
  assert.equal(state.nextcloudConfigured.value, true)
  // The schedule keeps the Nextcloud target when the component is installed.
  state.scheduleEnabled.value = true
  state.scheduleDestination.value = 'nextcloud'
  state.schedulePassword.value = 'schedule-pw'
  await state.saveSchedule()
  const saved = scheduleCalls.filter((call) => call.name === 'setBackupSchedule').at(-1)
  assert.equal(saved?.input.destination, 'nextcloud')
  unmount()
  ok('Nextcloud target defaults on and keeps list/config/schedule behaviour')
}

async function testNextcloudInstalledFalseHidesAndPreventsAllCalls() {
  for (const embedded of [false, true]) {
    const calls = []
    const scheduleCalls = []
    const nextcloud = nextcloudOverrides(calls)
    const fake = makeHost({
      ...nextcloud,
      ...scheduleOverrides(scheduleCalls),
    })
    const { state, props, unmount } = await mountPanel({
      host: fake.host,
      nextcloudInstalled: false,
      embedded,
    })
    await flush()
    assert.equal(
      state.nextcloudAvailable.value,
      false,
      `no Nextcloud target when disabled (embedded=${embedded})`,
    )
    assert.equal(
      nextcloud.ncCalls.includes('get'),
      false,
      `no Nextcloud config probe when disabled (embedded=${embedded})`,
    )

    // Preserve already configured settings in memory, but drop the transient
    // password as soon as the component disappears.
    state.nextcloudUrl.value = 'https://kept.example/remote.php/dav/files/teacher/'
    state.nextcloudUsername.value = 'kept-user'
    state.nextcloudPassword.value = 'kept-secret'
    props.nextcloudInstalled = true
    await flush()
    props.nextcloudInstalled = false
    await flush()
    assert.equal(state.nextcloudUrl.value, 'https://kept.example/remote.php/dav/files/teacher/')
    assert.equal(state.nextcloudUsername.value, 'kept-user')
    assert.equal(state.nextcloudPassword.value, '')

    // Calling a handler directly must never reach the host while disabled.
    await state.saveNextcloudConfigAction()
    await state.openNextcloudVersions()
    await state.downloadNextcloudVersion({ name: 'x.kgmbackup', size: 1 })
    await state.openNextcloudBackupChoice()
    await state.startNextcloudBackup()
    assert.deepEqual(nextcloud.ncCalls, [], `no Nextcloud host calls (embedded=${embedded})`)

    // A hidden Nextcloud schedule target is preserved locally but never
    // written back from the panel; local/WebDAV plans remain usable.
    state.scheduleDestination.value = 'nextcloud'
    state.scheduleEnabled.value = true
    state.scheduleEncrypted.value = true
    state.schedulePassword.value = 'schedule-pw'
    await state.saveSchedule()
    assert.equal(
      scheduleCalls.filter((call) => call.name === 'setBackupSchedule').length,
      0,
      'disabled Nextcloud schedule target is never saved',
    )

    // Generic WebDAV stays fully usable.
    await state.openWebdavVersions()
    assert.equal(state.webdavView.value, 'versions')
    assert.ok(fake.webdavCalls.some((call) => call.name === 'listWebdavVersions'))
    unmount()
  }
  ok('nextcloudInstalled=false hides Nextcloud and keeps WebDAV working in modal/embedded mounts')
}

async function testPersistedNextcloudScheduleCanSwitchWithoutComponent() {
  for (const target of ['webdav', 'local']) {
    const calls = []
    const scheduleCalls = []
    const nextcloud = nextcloudOverrides(calls)
    const fake = makeHost({
      ...nextcloud,
      ...scheduleOverrides(scheduleCalls, 'nextcloud'),
    })
    const { state, unmount } = await mountPanel({
      host: fake.host,
      nextcloudInstalled: false,
    })
    await flush()
    // The editor stays usable for ordinary destinations, but the missing
    // Nextcloud target is not selectable or auto-persisted on open.
    assert.equal(state.scheduleDestination.value, '')
    assert.equal(state.scheduleTargetUnavailable.value, true)
    assert.equal(
      scheduleCalls.filter((call) => call.name === 'setBackupSchedule').length,
      0,
      'opening the panel never rewrites the stored schedule',
    )
    assert.deepEqual(calls, [], 'opening the panel never probes Nextcloud')

    state.scheduleEnabled.value = true
    state.scheduleDestination.value = target
    if (target === 'local') {
      state.scheduleFolderDisplay.value = '合成备份文件夹'
    }
    await state.saveSchedule()
    const saved = scheduleCalls
      .filter((call) => call.name === 'setBackupSchedule')
      .at(-1)?.input
    assert.equal(saved?.destination, target)
    assert.equal(state.scheduleDestination.value, target)
    assert.equal(state.scheduleTargetUnavailable.value, false)
    assert.deepEqual(calls, [], 'saving local/WebDAV never probes Nextcloud')
    unmount()
  }
  const source = fs.readFileSync(panelFile, 'utf8')
  assert.match(source, /backup-schedule-unavailable-target/)
  assert.doesNotMatch(source, /v-else-if="scheduleTargetUnavailable"/)
  assert.match(source, /v-if="nextcloudAvailable" value="nextcloud"/)
  assert.match(source, /v-if="nextcloudAvailable"[\s\S]*?backup-nextcloud-summary/)
  ok('persisted Nextcloud schedule can be explicitly switched to WebDAV or local')
}

async function testPanelMountsReceiveNextcloudInstalledProp() {
  const appSource = fs.readFileSync(path.join(d1Dir, 'App.vue'), 'utf8')
  const panelTags = appSource.match(/<BackupRestorePanel[\s\S]*?\/>/g) ?? []
  assert.equal(panelTags.length, 2, 'embedded and standalone panel mounts')
  for (const tag of panelTags) {
    assert.match(tag, /:nextcloud-installed="nextcloudInstalled"/)
  }
  ok('both panel mounts are wired through the optional Nextcloud prop')
}

async function testBackupVersionDatesUseChineseFormatter() {
  const source = fs.readFileSync(panelFile, 'utf8')
  const matches = source.match(/formatBackupDisplayDate\(version\.modifiedAt\)/g) ?? []
  assert.equal(
    matches.length,
    2,
    'both WebDAV and Nextcloud version rows format their date',
  )
  assert.doesNotMatch(source, /\{\{\s*version\.modifiedAt\s*\}\}/)
  assert.match(source, /formatBackupDisplayDate\(preview\.createdAt\)/)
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
    view: 'transfer',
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
  props.view = 'transfer'
  await flush()
  assert.equal(state.password.value, '未提交的恢复密码')
  const source = fs.readFileSync(panelFile, 'utf8')
  assert.match(source, /v-if="showTransferSection" class="kgm-sheet"/)
  assert.match(source, /v-if="showScheduleSection && props\.mode === 'settings'"/)
  const settings = fs.readFileSync(path.join(d1Dir, 'views', 'SettingsView.vue'), 'utf8')
  assert.match(settings, /settings-backup-nav/)
  assert.match(settings, /v-show="activeBackupSection === 'transfer' \|\| activeBackupSection === 'schedule'"/)
  assert.match(settings, /settings-layout-backup/)
  assert.match(settings, /BACKUP_SECTIONS/)
  unmount()
  ok('backup sections keep the mounted panel and unsaved input; layout uses one sidebar')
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
    testBackupModeAndAutomaticScheduleBridge,
    testNextcloudInstalledDefaultKeepsExistingBehaviour,
    testNextcloudInstalledFalseHidesAndPreventsAllCalls,
    testPersistedNextcloudScheduleCanSwitchWithoutComponent,
    testPanelMountsReceiveNextcloudInstalledProp,
    testBackupVersionDatesUseChineseFormatter,
    testSetupPreviewDatesAndPortableAiWarningAreHonest,
    testSectionSwitchKeepsUnsavedPanelInput,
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
