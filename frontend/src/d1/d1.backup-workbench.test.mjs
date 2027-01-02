/**
 * WD4 G2-C workbench status domain and shared component checks (synthetic).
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
const componentFile = path.join(d1Dir, 'components', 'BackupWorkbenchStatus.vue')

let passed = 0
function ok(name) {
  passed += 1
  console.log(`  ok - ${name}`)
}

function transpile(source, file) {
  return ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      esModuleInterop: true,
    },
    fileName: file,
  }).outputText
}

function runTs(file) {
  const module = { exports: {} }
  const sandbox = {
    module,
    exports: module.exports,
    require: (spec) => {
      if (spec === 'vue') return vue
      throw new Error(`unexpected import ${spec}`)
    },
    console,
    Date,
    JSON,
    Math,
    Number,
    Set,
    Map,
    Promise,
    setTimeout,
    clearTimeout,
  }
  vm.runInNewContext(
    transpile(fs.readFileSync(file, 'utf8'), file),
    sandbox,
    { filename: file },
  )
  return module.exports
}

const wb = runTs(path.join(d1Dir, 'backupWorkbench.ts'))

function rawView(overrides = {}) {
  return {
    available: true,
    configured: true,
    consented: true,
    empty_root_confirmed: true,
    has_trusted_base: true,
    scope_code: 'scope_0123456789abcdef01234567',
    main_status: 'covered',
    main_text: 'RAW_SENTINEL_MAIN_TEXT',
    main_detail: 'RAW_SENTINEL_MAIN_DETAIL',
    parallel: [
      { code: 'unsaved_input', text: 'RAW_SENTINEL_TEXT' },
      { code: 'offline', text: 'RAW_SENTINEL_OFFLINE' },
      { code: 'unknown_code', text: 'SHOULD_BE_DROPPED' },
    ],
    local_change_seq: 7,
    covered_change_seq: 7,
    has_unuploaded_changes: false,
    has_unsaved_input: true,
    upload_unknown: false,
    uploading: false,
    package_verified_waiting_descriptor: false,
    descriptor_pending: false,
    relation_pending: false,
    restore_pending: false,
    config_pending: false,
    offline: false,
    recovery_required: false,
    last_confirmed_upload_at: '2027-01-02T10:00:00.000000Z',
    last_confirmed_upload_trigger: 'scheduled',
    adopted_at: '2027-01-02T15:00:00.000000Z',
    last_local_backup_at: '2027-01-02T11:00:00.000000Z',
    last_plan_success_at: '2027-01-02T10:00:00.000000Z',
    last_local_save_at: '2027-01-02T16:30:00.000000Z',
    last_check_at: '2027-01-02T13:00:00.000000Z',
    last_check_completed_at: '2027-01-02T13:00:00.000000Z',
    last_check_state: 'complete',
    last_check_result: 'safe_same_source',
    last_check_reason: 'COVERED',
    last_failure: null,
    relation: { classification: 'covered', reason: 'COVERED', branch_count: 1 },
    check_id: 'abc123def456abc123def456',
    view_revision: 'rev_abcdef0123456789',
    actions: {
      manual_check: { available: true },
      target_consent: { available: false, binding: null },
      empty_target_root: { available: false, binding: null },
    },
    device_id: 'SENTINEL_DEVICE',
    generation: 'SENTINEL_GENERATION',
    target: 'SENTINEL_TARGET',
    account: 'SENTINEL_ACCOUNT',
    url: 'https://SENTINEL_URL.invalid/',
    path: 'C:/SENTINEL_PATH',
    error: { code: 'SENTINEL_ERROR', message: 'SENTINEL_RAW_ERROR' },
    ...overrides,
  }
}

// --- normalization / leak-free display / strict time ------------------------
{
  const raw = rawView({
    main_detail: 'see https://SENTINEL_URL.invalid/ and C:/SENTINEL_PATH',
    last_failure: {
      code: 'SENTINEL_RAW_ERROR',
      message: 'SENTINEL_RAW_ERROR',
      at: '2027-01-02T12:00:00Z',
    },
    actions: {
      manual_check: { available: true },
      target_consent: { available: true, binding: 'not a token!SENTINEL' },
      empty_target_root: { available: true, binding: 'abcdefgh_12345678' },
    },
  })
  const view = wb.normalizeBackupWorkbenchStatus(raw)
  const rendered = JSON.stringify(view)
  for (const sentinel of [
    'SENTINEL_DEVICE',
    'SENTINEL_GENERATION',
    'SENTINEL_TARGET',
    'SENTINEL_ACCOUNT',
    'SENTINEL_URL',
    'SENTINEL_PATH',
    'SENTINEL_RAW_ERROR',
    'SENTINEL_ERROR',
    'RAW_SENTINEL_MAIN_TEXT',
    'RAW_SENTINEL_MAIN_DETAIL',
    'RAW_SENTINEL_TEXT',
    'RAW_SENTINEL_OFFLINE',
    'SHOULD_BE_DROPPED',
    'not a token!SENTINEL',
  ]) {
    assert.equal(rendered.includes(sentinel), false, sentinel)
  }
  assert.equal(view.mainStatus, 'covered')
  assert.equal(view.mainText, '本机已保存内容已备份到此目标')
  assert.equal(view.mainDetail.includes('RAW_SENTINEL'), false)
  assert.ok(view.parallel.some((item) => item.code === 'unsaved_input'))
  assert.equal(view.parallel.length, 1, 'derived parallel keeps only actual flags')
  assert.equal(view.parallel[0].text, '还有输入未保存')
  assert.match(view.lastConfirmedUploadAt, /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}（UTC[+-]\d{2}:\d{2}）$/)
  assert.equal(view.lastConfirmedUploadTrigger, 'scheduled')
  assert.equal(view.actions.targetConsent.available, false, 'invalid token is unavailable')
  assert.equal(view.actions.emptyTargetRoot.available, true)
  assert.equal(view.lastFailure.message, '操作未确认成功')
  assert.equal(view.lastCheckResultText, '核对到同一来源，未发现冲突')
  assert.equal(
    view.lastLocalSaveAt,
    wb.formatWorkbenchTime('2027-01-02T16:30:00.000000Z'),
  )

  // Counterexample D: a single contradictory mutation of a valid manual DTO
  // must never keep the covered green state.
  assert.equal(wb.normalizeBackupWorkbenchStatus(rawView()).mainStatus, 'covered')
  const withoutUploadUnknown = rawView()
  delete withoutUploadUnknown.upload_unknown
  const dMutations = [
    ['check_id null', rawView({ check_id: null })],
    ['missing upload_unknown', withoutUploadUnknown],
    ['string descriptor_pending', rawView({ descriptor_pending: 'yes' })],
    [
      'branch_count 2',
      rawView({
        relation: { classification: 'covered', reason: 'COVERED', branch_count: 2 },
      }),
    ],
    ['DIVERGED check reason', rawView({ last_check_reason: 'DIVERGED' })],
  ]
  for (const [label, mutated] of dMutations) {
    const result = wb.normalizeBackupWorkbenchStatus(mutated)
    assert.notEqual(result.mainStatus, 'covered', label)
  }

  // Missing valid target scope/revision/config blanks current WebDAV and
  // other target-related times while keeping the independent local folder
  // success and active-archive save time.
  for (const overrides of [
    { scope_code: null },
    { configured: false },
    { view_revision: null },
  ]) {
    const detached = wb.normalizeBackupWorkbenchStatus(rawView(overrides))
    assert.notEqual(detached.mainStatus, 'covered')
    assert.equal(detached.lastConfirmedUploadAt, null)
    assert.equal(detached.adoptedAt, null)
    assert.equal(detached.lastPlanSuccessAt, null)
    assert.equal(detached.lastCheckAt, null)
    assert.equal(detached.lastCheckCompletedAt, null)
    assert.equal(
      detached.lastLocalBackupAt,
      wb.formatWorkbenchTime('2027-01-02T11:00:00.000000Z'),
    )
    assert.equal(
      detached.lastLocalSaveAt,
      wb.formatWorkbenchTime('2027-01-02T16:30:00.000000Z'),
    )
  }

  // Same-scope failure/divergence/unsaved cannot erase confirmed history.
  for (const overrides of [
    {
      main_status: 'diverged',
      relation: { classification: 'diverged', reason: 'BOTH_MODIFIED', branch_count: 2 },
    },
    { main_status: 'upload_unknown', upload_unknown: true },
    { main_status: 'offline', offline: true },
    { main_status: 'local_unuploaded', has_unuploaded_changes: true },
    { has_unsaved_input: true },
  ]) {
    const kept = wb.normalizeBackupWorkbenchStatus(rawView(overrides))
    assert.ok(kept.lastConfirmedUploadAt, JSON.stringify(overrides))
  }

  // Real positive DTO style does not require a trigger, empty root or consent
  // for already attributable historical upload proof.
  const historicalOnly = rawView({
    last_confirmed_upload_trigger: undefined,
    adopted_at: null,
    consented: false,
    empty_root_confirmed: false,
  })
  assert.equal(wb.normalizeBackupWorkbenchStatus(historicalOnly).mainStatus, 'covered')

  // E: active-archive local save time is independent of target availability
  // and only valid strict ISO instants are shown; no other time substitutes.
  const saveTime = wb.normalizeBackupWorkbenchStatus(
    rawView({ configured: false, last_local_save_at: '2027-01-02T16:30:00.000000Z' }),
  )
  assert.equal(saveTime.mainStatus, 'unconfigured')
  assert.equal(
    saveTime.lastLocalSaveAt,
    wb.formatWorkbenchTime('2027-01-02T16:30:00.000000Z'),
  )
  for (const bad of [null, '', '2027-02-30T10:00:00Z', '2027-01-02 10:00:00']) {
    const blank = wb.normalizeBackupWorkbenchStatus(
      rawView({ last_local_save_at: bad }),
    )
    assert.equal(blank.lastLocalSaveAt, null, String(bad))
  }

  // Strict ISO calendar and timezone validation: malformed dates never roll
  // into another day, missing timezone never assumes UTC.
  assert.equal(wb.formatWorkbenchTime('2027-11-31T10:00:00Z'), null)
  assert.equal(wb.formatWorkbenchTime('2027-02-29T10:00:00Z'), null)
  assert.equal(wb.formatWorkbenchTime('2028-02-29T10:00:00Z') !== null, true)
  assert.equal(wb.formatWorkbenchTime('2027-01-02T10:00:00+14:00') !== null, true)
  assert.equal(wb.formatWorkbenchTime('2027-01-02T10:00:00+14:01'), null)
  assert.equal(wb.formatWorkbenchTime('2027-01-02T10:00:00+15:00'), null)
  assert.equal(wb.formatWorkbenchTime('2027-01-02T24:00:00Z'), null)
  assert.equal(wb.formatWorkbenchTime('2027-01-02T10:00:00'), null)
  assert.equal(wb.formatWorkbenchTime('not-a-time'), null)

  const guide = wb.normalizeBackupWorkbenchStatus(
    rawView({
      main_status: 'first_backup_required',
      first_backup_required: true,
      last_confirmed_upload_at: null,
      last_confirmed_upload_trigger: null,
      adopted_at: null,
      local_change_seq: 0,
      covered_change_seq: 0,
      actions: {
        manual_check: { available: true },
        target_consent: { available: false, binding: null },
        empty_target_root: { available: false, binding: null },
      },
    }),
  )
  assert.equal(guide.firstBackupRequired, true)
  assert.equal(guide.mainStatus, 'first_backup_required')
  assert.match(guide.mainText + guide.mainDetail, /首次手动备份/)
  assert.equal(guide.lastConfirmedUploadAt, null)

  const unavailable = wb.normalizeBackupWorkbenchStatus({
    available: false,
    main_status: 'covered',
    main_text: 'SENTINEL_FAKE_SUCCESS',
    main_detail: 'SENTINEL_RAW_DETAIL',
    error: { code: 'HOST_CORE_UNAVAILABLE', message: 'SENTINEL_RAW_ERROR' },
    last_confirmed_upload_at: '2027-01-02T10:00:00Z',
  })
  assert.equal(unavailable.available, false)
  assert.equal(unavailable.mainStatus, 'unavailable')
  assert.equal(JSON.stringify(unavailable).includes('SENTINEL'), false)
  assert.match(unavailable.mainDetail, /尚未提供新的工作台状态/)

  const malformed = wb.normalizeBackupWorkbenchStatus({
    available: true,
    main_status: 'covered',
    main_text: 'SENTINEL_FAKE_SUCCESS',
    last_confirmed_upload_at: 'bad',
    actions: { manual_check: { available: true } },
  })
  assert.notEqual(malformed.mainStatus, 'covered')
  assert.equal(malformed.mainStatus, 'unconfigured')
  assert.equal(malformed.mainText.includes('SENTINEL'), false)
  assert.equal(malformed.lastConfirmedUploadAt, null)
  assert.equal(wb.normalizeBackupWorkbenchStatus(null).available, false)

  // Contradictory "covered" payloads never show success and keep only safe
  // whitelisted text, including history when a real upload proof remains.
  const contradict = wb.normalizeBackupWorkbenchStatus(
    rawView({
      upload_unknown: true,
      has_unuploaded_changes: true,
      main_detail: 'SENTINEL_LEGACY_SUCCESS',
      parallel: [{ code: 'offline', text: 'SENTINEL_RAW_PARALLEL' }],
    }),
  )
  assert.notEqual(contradict.mainStatus, 'covered')
  assert.equal(contradict.mainStatus, 'upload_unknown')
  assert.equal(JSON.stringify(contradict).includes('SENTINEL'), false)
  assert.ok(contradict.parallel.some((item) => item.code === 'unuploaded'))
  assert.ok(contradict.lastConfirmedUploadAt, 'real historical upload stays visible')

  const malformedDate = wb.normalizeBackupWorkbenchStatus(
    rawView({
      last_confirmed_upload_at: '2027-11-31T10:00:00Z',
      adopted_at: null,
    }),
  )
  assert.notEqual(malformedDate.mainStatus, 'covered')
  assert.equal(malformedDate.lastConfirmedUploadAt, null)
  assert.equal(JSON.stringify(malformedDate).includes('12-01'), false)

  const badCheck = wb.normalizeBackupWorkbenchStatus(
    rawView({
      last_check_state: 'checking',
      last_check_result: 'checking',
      last_check_completed_at: null,
    }),
  )
  assert.notEqual(badCheck.mainStatus, 'covered')
  assert.equal(badCheck.mainStatus, 'checking')

  const mismatch = wb.normalizeBackupWorkbenchStatus(
    rawView({ local_change_seq: 8, covered_change_seq: 7 }),
  )
  assert.notEqual(mismatch.mainStatus, 'covered')

  const unconfigured = wb.normalizeBackupWorkbenchStatus(
    rawView({ configured: false }),
  )
  assert.equal(unconfigured.mainStatus, 'unconfigured')
  assert.equal(unconfigured.configured, false)

  const badScope = wb.normalizeBackupWorkbenchStatus(
    rawView({ scope_code: 'SENTINEL_SCOPE' }),
  )
  assert.notEqual(badScope.mainStatus, 'covered')
  assert.equal(badScope.scopeCode, null)

  const pending = wb.normalizeBackupWorkbenchStatus(
    rawView({ relation_pending: true }),
  )
  assert.notEqual(pending.mainStatus, 'covered')

  const firstContradiction = wb.normalizeBackupWorkbenchStatus(
    rawView({ main_status: 'covered', first_backup_required: true }),
  )
  assert.notEqual(firstContradiction.mainStatus, 'covered')
  assert.notEqual(firstContradiction.mainStatus, 'first_backup_required')

  // Historical success remains visible under a separate warning, and only
  // whitelisted status/reason text is ever produced.
  const failedAfterSuccess = wb.normalizeBackupWorkbenchStatus(
    rawView({
      main_status: 'diverged',
      relation: { classification: 'diverged', reason: 'BOTH_MODIFIED', branch_count: 2 },
      main_detail: 'SENTINEL_DIVERGED_DETAIL',
    }),
  )
  assert.equal(failedAfterSuccess.mainStatus, 'diverged')
  assert.ok(failedAfterSuccess.lastConfirmedUploadAt)
  assert.equal(JSON.stringify(failedAfterSuccess).includes('SENTINEL'), false)

  for (const marker of [
    '核实',
    '同一目录',
    '时间',
    '大小',
    '设备代号',
    '多次关联',
    '网络流量',
    '不会自动接续',
    '不是身份认证',
    '自动备份计划',
  ]) {
    assert.ok(wb.WORKBENCH_ADR_NOTICE.includes(marker), `notice includes ${marker}`)
  }
  assert.equal(wb.WORKBENCH_ADR_NOTICE.includes('当前 WebDAV 目录是私有备份空间'), false)
  ok('workbench normalization strips raw fields, validates success/time and emits whitelisted facts')
}

// --- controller: single-flight refresh, action generations, unsaved backoff -
function deferred() {
  let resolve
  let reject
  const promise = new Promise((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

async function flush() {
  await Promise.resolve()
  await Promise.resolve()
  await new Promise((resolve) => setTimeout(resolve, 0))
}

{
  const calls = []
  const responses = []
  const host = {
    getBackupWorkbenchStatus: async () => {
      calls.push('status')
      return await responses.shift().promise
    },
    setBackupWorkbenchUnsavedInput: async (payload) => {
      calls.push(['unsaved', payload])
      return { ok: true, accepted: true, unsaved_input: payload.unsavedInput, seq: payload.seq }
    },
    startBackupWorkbenchCheck: async () => {
      calls.push('check')
      return { ok: true, accepted: true, check_id: 'check12345678' }
    },
    confirmBackupWorkbenchTargetConsent: async (payload) => {
      calls.push(['consent', payload])
      return { ok: true, consented: true }
    },
    confirmBackupWorkbenchEmptyTargetRoot: async (payload) => {
      calls.push(['empty', payload])
      return { ok: false, error: { code: 'WORKBENCH_CONFIRMATION_INVALID', message: 'SENTINEL_ERR' } }
    },
  }
  const controller = wb.createBackupWorkbenchController({ host })
  controller.setPage('ticket-page-1', 1)
  await flush()
  assert.equal(controller.getState().pageReady, true)

  // Sequential authoritative responses (not max timestamp).
  const first = deferred()
  responses.push(first)
  const p1 = controller.refresh()
  // Automatic refresh must not overlap an in-flight read and must not starve.
  const p2 = controller.refresh()
  assert.equal(calls.filter((x) => x === 'status').length, 1)
  first.resolve(rawView({ view_revision: 'rev_first' }))
  await Promise.all([p1, p2])
  const second = deferred()
  responses.push(second)
  const p3 = controller.refresh()
  second.resolve(
    rawView({
      last_confirmed_upload_at: '2027-01-02T09:30:00.000000Z',
      view_revision: 'rev_rollback',
    }),
  )
  await p3
  assert.equal(
    controller.getState().view.lastConfirmedUploadAt,
    wb.formatWorkbenchTime('2027-01-02T09:30:00.000000Z'),
    'clock rollback is displayed by confirmation order, not max time',
  )

  // A forced refresh during an in-flight read is coalesced into one follow-up.
  const forcedFirst = deferred()
  const forcedSecond = deferred()
  responses.push(forcedFirst, forcedSecond)
  const pf = controller.refresh()
  const pf2 = controller.refresh({ force: true })
  assert.equal(calls.filter((x) => x === 'status').length, 3)
  forcedFirst.resolve(rawView({ view_revision: 'rev_first_forced' }))
  await pf
  await flush()
  assert.equal(calls.filter((x) => x === 'status').length, 4)
  forcedSecond.resolve(rawView({ view_revision: 'rev_second_forced' }))
  await pf2
  await flush()
  assert.equal(controller.getState().view.viewRevision, 'rev_second_forced')

  // Read failure clears old success.
  controller.holdRefresh(true)
  const statusBefore = calls.filter((x) => x === 'status').length
  await controller.refresh()
  assert.equal(calls.filter((x) => x === 'status').length, statusBefore)
  controller.holdRefresh(false)
  const failed = deferred()
  responses.push(failed)
  const failedRefresh = controller.refresh()
  failed.reject(new Error('SENTINEL_DROP'))
  await failedRefresh
  assert.equal(controller.getState().readFailed, true)
  assert.equal(controller.getState().view.available, false)
  assert.equal(controller.getState().view.lastConfirmedUploadAt, null)
  assert.equal(JSON.stringify(controller.getState()).includes('SENTINEL'), false)

  // Action checks use the exact current offered binding; stale binding is
  // refused locally and never reaches the host.
  const actionView = rawView({
    actions: {
      manual_check: { available: true },
      target_consent: { available: true, binding: 'abcdefgh_12345678' },
      empty_target_root: { available: true, binding: 'zzzzzzzz_12345678' },
    },
  })
  const good = deferred()
  responses.push(good)
  const pr = controller.refresh()
  good.resolve(actionView)
  await pr
  await controller.confirmConsent('newbinding_12345678')
  assert.equal(
    calls.some((x) => Array.isArray(x) && x[0] === 'consent'),
    false,
  )
  assert.match(controller.getState().actionError, /确认已失效/)
  controller.clearActionMessages()

  // clearStatus invalidates an in-flight action: its late ok reply must not
  // revive a view, notice, busy state or trigger a refresh. It also releases
  // a held refresh.
  const lateCheck = deferred()
  host.startBackupWorkbenchCheck = async () => {
    calls.push('check-late')
    return await lateCheck.promise
  }
  const checking = controller.startCheck()
  await flush()
  assert.equal(controller.getState().busyAction, 'check')
  const statusAfterCheck = calls.filter((x) => x === 'status').length
  controller.holdRefresh(true)
  controller.clearStatus()
  assert.equal(controller.getState().view, null)
  assert.equal(controller.getState().busyAction, null)
  assert.equal(controller.getState().loading, false)
  assert.equal(controller.getState().actionNotice, '')
  lateCheck.resolve({ ok: true, check_id: 'check-late' })
  await checking
  await flush()
  assert.equal(controller.getState().view, null)
  assert.equal(controller.getState().actionNotice, '')
  assert.equal(calls.filter((x) => x === 'status').length, statusAfterCheck)
  // Hold was released by clearStatus: a plain refresh reaches the host again.
  const afterClear = deferred()
  responses.push(afterClear)
  const prClear = controller.refresh()
  assert.equal(calls.filter((x) => x === 'status').length, statusAfterCheck + 1)
  afterClear.resolve(actionView)
  await prClear

  // Duplicate submit while pending never sends a second request.
  const pendingConsent = deferred()
  let consentCalls = 0
  host.confirmBackupWorkbenchTargetConsent = async (payload) => {
    consentCalls += 1
    calls.push(['consent', payload])
    return await pendingConsent.promise
  }
  const consent = controller.confirmConsent('abcdefgh_12345678')
  await flush()
  await controller.confirmConsent('abcdefgh_12345678')
  assert.equal(consentCalls, 1)
  controller.holdRefresh(true)
  const afterConsent = deferred()
  responses.push(afterConsent)
  pendingConsent.resolve({ ok: true, consented: true })
  await flush()
  afterConsent.resolve(
    rawView({
      consented: true,
      empty_root_confirmed: false,
      actions: {
        manual_check: { available: true },
        target_consent: { available: false, binding: null },
        empty_target_root: { available: true, binding: 'zzzzzzzz_12345678' },
      },
    }),
  )
  await consent
  await flush()
  controller.holdRefresh(false)

  const emptyResult = controller.confirmEmptyRoot('zzzzzzzz_12345678')
  await emptyResult
  assert.equal(controller.getState().actionError, '确认已失效，请关闭后刷新状态再重试。')
  assert.equal(JSON.stringify(controller.getState()).includes('SENTINEL_ERR'), false)

  // Old action scope cannot write after page change.
  const oldPageView = rawView({
    actions: {
      manual_check: { available: true },
      target_consent: { available: true, binding: 'oldbinding_12345678' },
      empty_target_root: { available: false, binding: null },
    },
  })
  const loadOld = deferred()
  responses.push(loadOld)
  const prOld = controller.refresh()
  loadOld.resolve(oldPageView)
  await prOld
  const oldPending = deferred()
  host.confirmBackupWorkbenchTargetConsent = async (payload) => {
    calls.push(['consent-old', payload])
    return await oldPending.promise
  }
  const oldConsent = controller.confirmConsent('oldbinding_12345678')
  await flush()
  controller.setPage('ticket-page-2', 2)
  const newPageView = deferred()
  responses.push(newPageView)
  const prNew = controller.refresh()
  newPageView.resolve(actionView)
  await prNew
  oldPending.resolve({ ok: true, consented: true })
  await oldConsent
  await flush()
  assert.equal(controller.getState().view.scopeCode, 'scope_0123456789abcdef01234567')
  assert.equal(controller.getState().actionNotice, '')
  assert.equal(controller.getState().busyAction, null)

  // A manual check that completes during its follow-up refresh must clear the
  // stale "started" progress notice.
  host.startBackupWorkbenchCheck = async () => ({ ok: true, accepted: true })
  const checkRefresh = deferred()
  responses.push(checkRefresh)
  const checkFlow = controller.startCheck()
  await flush()
  checkRefresh.resolve(rawView({ view_revision: 'rev_check_complete' }))
  await checkFlow
  await flush()
  assert.equal(controller.getState().view.lastCheckState, 'complete')
  assert.equal(controller.getState().actionNotice, '')
  assert.equal(
    JSON.stringify(controller.getState()).includes('已开始检查'),
    false,
  )

  ok('controller keeps single-flight refresh, exact actions and clear/page generations')
}

// --- unsaved sync: no spin, no deadlock, page isolation ---------------------
{
  const calls = []
  let failuresLeft = 0
  let accept = true
  const host = {
    getBackupWorkbenchStatus: async () => rawView(),
    setBackupWorkbenchUnsavedInput: async (payload) => {
      calls.push({ ...payload })
      if (failuresLeft > 0) {
        failuresLeft -= 1
        return { ok: false, error: { code: 'BRIDGE_NOT_READY' } }
      }
      return accept
        ? { ok: true, accepted: true }
        : { ok: false, error: { code: 'BRIDGE_NOT_READY' } }
    },
    startBackupWorkbenchCheck: async () => ({ ok: true }),
    confirmBackupWorkbenchTargetConsent: async () => ({ ok: true }),
    confirmBackupWorkbenchEmptyTargetRoot: async () => ({ ok: true }),
  }
  let clock = 1000
  const controller = wb.createBackupWorkbenchController({
    host,
    now: () => clock,
  })
  controller.setPage('ticket-page-1', 1)
  await flush()
  assert.equal(calls.length, 1)
  assert.equal(calls[0].unsavedInput, false)
  assert.equal(calls[0].pageTicket, 'ticket-page-1')
  assert.equal(calls[0].seq, 1)

  // false accepted -> true first fails -> false (host already false) -> true
  // again must send true again instead of caching attempted=true forever.
  failuresLeft = 1
  controller.setUnsavedInput(true)
  await flush()
  assert.equal(calls.length, 2)
  assert.equal(calls[1].unsavedInput, true)
  assert.equal(calls[1].seq, 2)
  controller.setUnsavedInput(false)
  await flush()
  assert.equal(calls.length, 2, 'false already accepted needs no resend')
  controller.setUnsavedInput(true)
  await flush()
  assert.equal(calls.length, 3)
  assert.equal(calls[2].unsavedInput, true)
  assert.equal(calls[2].seq, 3)

  // Persistent failure: no microtask spin; retries wait for low-frequency
  // recheck with bounded backoff and recover after a real state change.
  accept = false
  const startCount = calls.length
  controller.setUnsavedInput(false)
  await flush()
  assert.equal(calls.length, startCount + 1)
  for (let i = 0; i < 30; i += 1) {
    controller.setUnsavedInput(false)
    await Promise.resolve()
  }
  await flush()
  assert.equal(calls.length, startCount + 1, 'no immediate retry loop')
  clock += 1000
  controller.setUnsavedInput(false)
  await flush()
  assert.equal(calls.length, startCount + 2, 'bounded low-frequency retry occurs')
  for (let i = 0; i < 10; i += 1) {
    controller.setUnsavedInput(false)
    await Promise.resolve()
  }
  await flush()
  assert.equal(calls.length, startCount + 2, 'backoff blocks repeated same-state spam')
  clock += 2000
  controller.setUnsavedInput(false)
  await flush()
  assert.equal(calls.length, startCount + 3)
  accept = true
  clock += 5000
  controller.setUnsavedInput(false)
  await flush()
  assert.equal(calls.at(-1).unsavedInput, false)

  // Page switch isolates a late reply from the old page.
  const oldPage = deferred()
  host.setBackupWorkbenchUnsavedInput = async (payload) => {
    calls.push({ ...payload })
    if (payload.pageTicket === 'ticket-old') return await oldPage.promise
    return { ok: true, accepted: true }
  }
  controller.setPage('ticket-old', 1)
  await flush()
  const oldPending = calls.find((c) => c.pageTicket === 'ticket-old')
  assert.ok(oldPending)
  controller.setPage('ticket-new', 2)
  controller.setUnsavedInput(true)
  await flush()
  const newCalls = calls.filter((c) => c.pageTicket === 'ticket-new')
  assert.equal(newCalls.at(-1).unsavedInput, true)
  assert.equal(newCalls.at(-1).seq, 2)
  oldPage.resolve({ ok: true, accepted: true })
  await flush()
  controller.setUnsavedInput(false)
  await flush()
  const finalNew = calls.filter((c) => c.pageTicket === 'ticket-new').at(-1)
  assert.equal(finalNew.unsavedInput, false)
  assert.equal(finalNew.seq, 3)
  assert.ok(finalNew.seq > newCalls.at(-1).seq)
  ok('unsaved sync retries on change/recheck with bounded backoff and ignores stale pages')
}

// --- shared component setup/template contract -------------------------------
{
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
  const wbModule = wb
  const js = transpile(script.content, componentFile)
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
        if (spec === '../backupWorkbench') return wbModule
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
    view: wb.normalizeBackupWorkbenchStatus(
      rawView({
        local_change_seq: 0,
        covered_change_seq: 0,
        actions: {
          manual_check: { available: true },
          target_consent: { available: true, binding: 'abcdefgh_12345678' },
          empty_target_root: { available: true, binding: 'zzzzzzzz_12345678' },
        },
      }),
    ),
    loading: false,
    readFailed: false,
    unsavedInput: true,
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

  // Compact mode: concise status/time/risk + detail entry only.
  const compactMatch = descriptor.template.content.match(
    /<template v-if="compact">([\s\S]*?)<\/template>/,
  )
  assert.ok(compactMatch, 'compact template branch exists')
  const compactTemplate = compactMatch[1]
  assert.match(compactTemplate, /backup-workbench-main/)
  assert.match(compactTemplate, /backup-workbench-main-time/)
  assert.match(compactTemplate, /backup-workbench-detail-link/)
  assert.match(compactTemplate, /查看详情/)
  assert.match(compactTemplate, /parallelNotices/)
  for (const forbidden of [
    'backup-workbench-adr-notice',
    'backup-workbench-next',
    'backup-workbench-detail"',
    'backup-workbench-check',
    'backup-workbench-consent',
    'backup-workbench-open-settings',
    'backup-workbench-manual-backup',
  ]) {
    assert.equal(compactTemplate.includes(forbidden), false, forbidden)
  }
  assert.equal(state.compactTimeVisible.value, true)
  state.onOpenDetail()
  assert.deepEqual(emitted.at(-1), ['open-detail'])

  // Detail facts never render raw sequence numbers or internal reasons.
  assert.equal(state.mainText.value, '本机已保存内容已备份到此目标')
  assert.ok(state.mainTimeText.value.includes(wb.formatWorkbenchTime('2027-01-02T10:00:00.000000Z')))
  assert.match(state.mainTimeText.value, /定时/)
  const facts = state.detailFacts.value.join('\n')
  assert.equal(facts.includes('本机保存位置'), false)
  assert.equal(facts.includes('目标确认位置'), false)
  assert.equal(facts.includes('本机保存位置0'), false)
  assert.match(facts, /本机当前档案最近保存：/)
  assert.match(facts, /检查时间：/)
  assert.match(facts, /检查结果：核对到同一来源/)
  assert.equal(JSON.stringify(state.detailFacts.value).includes('COVERED'), false)
  assert.equal(state.parallelNotices.value.some((item) => item.code === 'unsaved_input'), false)
  assert.ok(source.includes('data-d1="backup-workbench-time-note"'))
  assert.ok(source.includes('时间按本机时区显示，版本先后以来源核对为准'))
  assert.ok(source.includes('可能为恢复前记录'))

  // no_trusted_base guidance: never instruct empty-root confirmation unless
  // the host explicitly offers that verified-empty action; already consented
  // targets do not repeat the permission prompt.
  for (const item of [
    {
      consented: false,
      actions: {
        manual_check: { available: true },
        target_consent: { available: true, binding: 'abcdefgh_12345678' },
        empty_target_root: { available: false, binding: null },
      },
    },
    {
      consented: true,
      actions: {
        manual_check: { available: true },
        target_consent: { available: false, binding: null },
        empty_target_root: { available: false, binding: null },
      },
    },
    {
      consented: false,
      actions: {
        manual_check: { available: false },
        target_consent: { available: false, binding: null },
        empty_target_root: { available: false, binding: null },
      },
    },
  ]) {
    props.view = wb.normalizeBackupWorkbenchStatus(
      rawView({
        main_status: 'no_trusted_base',
        consented: item.consented,
        empty_root_confirmed: false,
        has_trusted_base: false,
        actions: item.actions,
      }),
    )
    await vue.nextTick()
    assert.equal(state.showEmptyRootAction.value, false)
    if (item.consented) assert.equal(state.showConsentAction.value, false)
    assert.equal(
      /确认空目录起点|确认空目录/.test(state.nextStep.value),
      false,
      state.nextStep.value,
    )
    if (item.consented) {
      assert.equal(state.nextStep.value.includes('确认许可'), false)
      assert.equal(state.nextStep.value.includes('确认目标许可'), false)
    }
  }
  // Only the explicitly offered verified-empty action unlocks empty-root CTA.
  props.view = wb.normalizeBackupWorkbenchStatus(
    rawView({
      main_status: 'no_trusted_base',
      consented: true,
      empty_root_confirmed: false,
      has_trusted_base: false,
      first_backup_required: false,
      actions: {
        manual_check: { available: true },
        target_consent: { available: false, binding: null },
        empty_target_root: { available: true, binding: 'zzzzzzzz_12345678' },
      },
    }),
  )
  await vue.nextTick()
  assert.equal(state.showEmptyRootAction.value, true)
  assert.match(state.nextStep.value, /确认空目录起点/)
  // Existing target attribution tests continue with a valid view.
  props.view = wb.normalizeBackupWorkbenchStatus(rawView())

  // Unconfigured state only offers the settings entry, not a useless row.
  props.view = wb.normalizeBackupWorkbenchStatus(
    rawView({ configured: false, consented: false, empty_root_confirmed: false }),
  )
  await vue.nextTick()
  assert.equal(state.showCheckAction.value, false)
  assert.equal(state.showConsentAction.value, false)
  assert.equal(state.showEmptyRootAction.value, false)
  assert.equal(state.showManualBackupAction.value, false)
  assert.equal(state.showSettingsAction.value, true)

  // Confirmation dialog: safe initial focus on cancel, focus trap, escape and
  // cancel restore trigger, background refresh never steals focus, stale
  // binding closes and cannot submit, unmount releases the refresh hold.
  const makeTrigger = (name) => ({
    name,
    isConnected: true,
    focusCount: 0,
    focus() {
      this.focusCount += 1
      active = this
    },
  })
  const trigger = makeTrigger('trigger')
  const outside = makeTrigger('outside')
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
  props.view = wb.normalizeBackupWorkbenchStatus(
    rawView({
      actions: {
        manual_check: { available: true },
        target_consent: { available: true, binding: 'abcdefgh_12345678' },
        empty_target_root: { available: true, binding: 'zzzzzzzz_12345678' },
      },
    }),
  )
  await vue.nextTick()
  active = trigger
  emitted.length = 0
  state.openConsentConfirm()
  assert.deepEqual(emitted.at(-1), ['hold-refresh', true])
  assert.equal(state.pendingBinding.value, 'abcdefgh_12345678')
  await vue.nextTick()
  assert.equal(state.confirmCancelButton.value, active, 'safe initial focus is cancel, not submit')
  assert.equal(fakeSubmit.focusCount, 0)

  const tabEvent = (shiftKey) => {
    const event = {
      key: 'Tab',
      shiftKey,
      prevented: false,
      preventDefault() {
        this.prevented = true
      },
      stopPropagation() {},
    }
    state.onConfirmKeydown(event)
    return event
  }
  let event = tabEvent(false)
  assert.equal(event.prevented, true, 'Tab from last focusable is trapped')
  assert.equal(state.confirmSubmitButton.value, active)
  event = tabEvent(true)
  assert.equal(event.prevented, true, 'Shift+Tab from first focusable is trapped')
  assert.equal(state.confirmCancelButton.value, active)
  // A background refresh with the same binding never closes the dialog or
  // steals focus.
  const focusBefore = fakeCancel.focusCount
  props.view = wb.normalizeBackupWorkbenchStatus(
    rawView({
      view_revision: 'rev_background_refresh',
      last_check_at: '2027-01-02T13:05:00.000000Z',
      actions: {
        manual_check: { available: true },
        target_consent: { available: true, binding: 'abcdefgh_12345678' },
        empty_target_root: { available: true, binding: 'zzzzzzzz_12345678' },
      },
    }),
  )
  await vue.nextTick()
  assert.equal(state.confirmAction.value, 'consent')
  assert.equal(state.pendingBinding.value, 'abcdefgh_12345678')
  assert.equal(state.confirmCancelButton.value, active)
  assert.equal(fakeCancel.focusCount, focusBefore)

  // Escape closes and restores trigger focus, releasing hold.
  emitted.length = 0
  state.onConfirmKeydown({
    key: 'Escape',
    preventDefault() {},
    stopPropagation() {},
  })
  assert.equal(state.confirmAction.value, null)
  assert.deepEqual(emitted.at(-1), ['hold-refresh', false])
  assert.equal(active, trigger)
  assert.ok(trigger.focusCount >= 1)

  // Cancel restores trigger focus too.
  emitted.length = 0
  active = trigger
  state.openEmptyRootConfirm()
  await vue.nextTick()
  assert.equal(state.confirmCancelButton.value, active)
  state.closeConfirm({ restoreFocus: true })
  assert.equal(active, trigger)
  assert.deepEqual(emitted.at(-1), ['hold-refresh', false])

  // Binding invalidation: dialog closes, hold released, stale binding cannot
  // submit, and background refresh does not steal focus from an outside field.
  emitted.length = 0
  active = trigger
  state.openConsentConfirm()
  await vue.nextTick()
  assert.equal(state.confirmAction.value, 'consent')
  active = outside
  props.view = wb.normalizeBackupWorkbenchStatus(
    rawView({
      actions: {
        manual_check: { available: true },
        target_consent: { available: true, binding: 'newbinding_12345678' },
        empty_target_root: { available: false, binding: null },
      },
    }),
  )
  await vue.nextTick()
  assert.equal(state.confirmAction.value, null)
  assert.equal(state.pendingBinding.value, '')
  assert.deepEqual(emitted.at(-1), ['hold-refresh', false])
  assert.equal(active, outside, 'background close does not steal outside focus')
  assert.equal(outside.focusCount, 0)
  const beforeSubmit = emitted.length
  state.submitConfirm()
  assert.equal(emitted.length, beforeSubmit, 'invalidated binding never submits')

  // Reopen captures the new binding, and unmount releases hold without
  // restoring focus.
  state.openConsentConfirm()
  await vue.nextTick()
  assert.equal(state.pendingBinding.value, 'newbinding_12345678')
  // A close-freeze generation closes the dialog and releases the refresh hold
  // without moving focus.
  emitted.length = 0
  const activeBeforeFreeze = active
  props.frozen = true
  await vue.nextTick()
  assert.equal(state.confirmAction.value, null)
  assert.deepEqual(emitted.at(-1), ['hold-refresh', false])
  assert.equal(active, activeBeforeFreeze)
  assert.equal(outside.focusCount, 0)
  props.frozen = false
  await vue.nextTick()
  state.openConsentConfirm()
  await vue.nextTick()
  emitted.length = 0
  active = outside
  for (const hook of unmountHooks) hook()
  assert.deepEqual(emitted.at(-1), ['hold-refresh', false])
  assert.equal(state.confirmAction.value, null)
  assert.equal(outside.focusCount, 0)

  for (const marker of [
    'data-d1="backup-workbench-status"',
    'data-d1="backup-workbench-main"',
    'data-d1="backup-workbench-main-time"',
    'data-d1="backup-workbench-parallel"',
    'data-d1="backup-workbench-unsaved"',
    'data-d1="backup-workbench-next"',
    'data-d1="backup-workbench-adr-notice"',
    'data-d1="backup-workbench-consent-notice"',
    'data-d1="backup-workbench-confirm"',
    'data-d1="backup-workbench-confirm-submit"',
    'data-d1="backup-workbench-confirm-cancel"',
    'data-d1="backup-workbench-detail-link"',
    'backup-workbench-check',
    'backup-workbench-consent',
    'backup-workbench-empty-root',
    'backup-workbench-manual-backup',
    'aria-modal="true"',
    'focus-visible',
  ]) {
    assert.ok(source.includes(marker), `missing template marker ${marker}`)
  }
  for (const forbidden of ['PROPFIND', 'scope_code', 'view_revision', 'check_id', 'http://', 'https://']) {
    assert.equal(source.includes(forbidden), false, `no raw protocol/id in component: ${forbidden}`)
  }
  ok('shared component keeps compact/detail text, safe focus trap, binding invalidation and hold release')
}

console.log(`\nbackup-workbench: ${passed} checks passed`)
