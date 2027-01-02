/**
 * B2 host-adapter integration checks (Node, no WebView2).
 *
 * The fake ``window.pywebview.api`` mirrors the snake_case host replies; the
 * adapter must expose only camelCase opaque ids/DTOs, throw allowlisted host
 * errors, and never resend a start/confirm side effect.
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import { parse, compileTemplate } from '@vue/compiler-sfc'
import * as vue from 'vue'
import ts from 'typescript'
import { createBackupRestoreHost } from './bridge.ts'

let passed = 0
function ok(name) {
  passed += 1
  console.log(`  ok - ${name}`)
}

function installApi(api) {
  globalThis.window = { pywebview: { api } }
}

function baseStatus(overrides = {}) {
  return {
    request_id: 'req-1',
    operation_id: 'op-1',
    generation: 3,
    kind: 'restore',
    phase: 'preview',
    progress: null,
    preview: {
      package_name: 'sample.kgmbackup',
      created_at: '2026-10-31T00:00:00Z',
      app_version: '0.1.0',
      source_revision: '0005',
      preview_id: 'preview-token',
      profile_name: '王老师',
      class_name: '中一班',
      term_names: ['上学期', '下学期'],
      counts: { daily_plans: 4, observations: 5, assets: 6 },
      credential_configured: true,
      credential_ready: false,
    },
    protection: {
      display_text:
        '恢复前保护副本：D:\\备份\\保护副本。自动保留，不会自动删除。',
    },
    error: null,
    cancel_requested: false,
    stale: false,
    reopened: false,
    ...overrides,
  }
}

// --- startup / dialogs ------------------------------------------------------
{
  const calls = []
  installApi({
    async get_startup_maintenance_state() {
      return { state: 'ready' }
    },
    async choose_backup_target() {
      calls.push('backup-dialog')
      return {
        ok: true,
        target: { target_id: 'target-1', display_name: '我的备份.kgmbackup' },
      }
    },
    async choose_restore_source() {
      calls.push('restore-dialog')
      return {
        ok: true,
        selection: {
          selection_id: 'selection-1',
          display_name: '旧备份.kgmbackup',
          encrypted: true,
        },
      }
    },
  })
  const host = createBackupRestoreHost()
  assert.deepEqual(await host.getStartupMaintenanceState(), { state: 'ready' })
  assert.deepEqual(await host.chooseBackupTarget(), {
    ok: true,
    target: { targetId: 'target-1', displayName: '我的备份.kgmbackup' },
  })
  assert.deepEqual(await host.chooseRestoreSource(), {
    ok: true,
    selection: {
      selectionId: 'selection-1',
      displayName: '旧备份.kgmbackup',
      encrypted: true,
    },
  })
  assert.deepEqual(calls, ['backup-dialog', 'restore-dialog'])
  ok('dialogs expose only opaque ids and display names')
}

{
  installApi({
    async choose_backup_target() {
      return { ok: false, canceled: true }
    },
    async choose_restore_source() {
      return { ok: false, canceled: true }
    },
  })
  const host = createBackupRestoreHost()
  assert.deepEqual(await host.chooseBackupTarget(), { ok: false, canceled: true })
  assert.deepEqual(await host.chooseRestoreSource(), {
    ok: false,
    canceled: true,
  })
  ok('dialog cancellation is honest, not an error')
}

// --- start / verify / confirm payloads and idempotent refs ------------------
{
  const requests = []
  installApi({
    async start_backup(payload) {
      requests.push(['backup', payload])
      return { request_id: payload.request_id, operation_id: 'op-b', generation: 1 }
    },
    async start_restore_verify(payload) {
      requests.push(['verify', payload])
      return { request_id: payload.request_id, operation_id: 'op-r', generation: 2 }
    },
    async confirm_restore(payload) {
      requests.push(['confirm', payload])
      return { request_id: payload.request_id, operation_id: 'op-r', generation: 3 }
    },
  })
  const host = createBackupRestoreHost()
  assert.deepEqual(
    await host.startBackup({
      requestId: 'req-b',
      targetId: 'target-1',
      password: 'secret',
      explicitPlaintext: false,
    }),
    { requestId: 'req-b', operationId: 'op-b', generation: 1 },
  )
  assert.deepEqual(
    await host.startRestoreVerify({
      requestId: 'req-r',
      selectionId: 'selection-1',
      password: null,
    }),
    { requestId: 'req-r', operationId: 'op-r', generation: 2 },
  )
  assert.deepEqual(
    await host.confirmRestore({
      requestId: 'req-c',
      operationId: 'op-r',
      generation: 2,
      confirmationToken: 'preview-token',
    }),
    { requestId: 'req-c', operationId: 'op-r', generation: 3 },
  )
  assert.deepEqual(requests, [
    [
      'backup',
      {
        request_id: 'req-b',
        target_id: 'target-1',
        password: 'secret',
        explicit_plaintext: false,
      },
    ],
    ['verify', { request_id: 'req-r', selection_id: 'selection-1', password: null }],
    [
      'confirm',
      {
        request_id: 'req-c',
        operation_id: 'op-r',
        generation: 2,
        confirmation_token: 'preview-token',
      },
    ],
  ])
  ok('start/verify/confirm convert camelCase input exactly once')
}

// The AI-config opt-in is the only thing that ever adds an
// ``include_ai_config`` field: default/omitted keeps the historical payload
// byte-for-byte, and an explicit choice sends exactly ``true`` (never false).
{
  const requests = []
  installApi({
    async start_backup(payload) {
      requests.push(payload)
      return { request_id: payload.request_id, operation_id: 'op-ai', generation: 1 }
    },
  })
  const host = createBackupRestoreHost()
  await host.startBackup({
    requestId: 'req-default',
    targetId: 'target-1',
    password: 'secret',
    explicitPlaintext: false,
  })
  await host.startBackup({
    requestId: 'req-optin',
    targetId: 'target-1',
    password: 'secret',
    explicitPlaintext: false,
    includeAiConfig: true,
  })
  assert.equal(
    'include_ai_config' in requests[0],
    false,
    'a default backup omits the field entirely (old bridge contract)',
  )
  assert.equal(requests[1].include_ai_config, true, 'an explicit opt-in sends true')
  ok('AI-config inclusion is explicit opt-in only')
}

{
  installApi({
    async start_backup() {
      return { error: { code: 'REQUEST_CONFLICT', message: '同一请求 ID 对应了不同操作' } }
    },
    async confirm_restore() {
      return { error: { code: 'PREVIEW_STALE', message: '预览已失效，请重新校验' } }
    },
  })
  const host = createBackupRestoreHost()
  await assert.rejects(
    () =>
      host.startBackup({
        requestId: 'req',
        targetId: 't',
        password: null,
        explicitPlaintext: true,
      }),
    /REQUEST_CONFLICT/,
  )
  await assert.rejects(
    () =>
      host.confirmRestore({
        requestId: 'req',
        operationId: 'op',
        generation: 1,
        confirmationToken: 'x',
      }),
    /PREVIEW_STALE/,
  )
  ok('host error DTOs surface as allowlisted codes, not raw payloads')
}

// --- query / cancel ---------------------------------------------------------
{
  const lookups = []
  installApi({
    async query_maintenance(payload) {
      lookups.push(payload)
      if ('request_id' in payload && payload.request_id === 'missing') {
        return { state: 'unknown' }
      }
      if ('operation_id' in payload && payload.generation === 99) {
        return { state: 'unknown' }
      }
      return { state: 'found', status: baseStatus() }
    },
    async cancel_maintenance(payload) {
      lookups.push(payload)
      return { accepted: false, state: 'too_late' }
    },
  })
  const host = createBackupRestoreHost()
  const byRequest = await host.queryMaintenance({ requestId: 'req-1' })
  assert.equal(byRequest.state, 'found')
  assert.equal(byRequest.status.requestId, 'req-1')
  assert.equal(byRequest.status.operationId, 'op-1')
  assert.equal(byRequest.status.generation, 3)
  assert.equal(byRequest.status.preview.displayName, 'sample.kgmbackup')
  assert.equal(byRequest.status.preview.confirmationToken, 'preview-token')
  assert.equal(byRequest.status.preview.termLabel, '上学期、下学期')
  assert.deepEqual(byRequest.status.preview.counts, {
    plans: 4,
    observations: 5,
    photos: 6,
    others: 0,
  })
  assert.equal(byRequest.status.preview.credentialAvailability, 'needs_reentry')
  assert.equal(
    byRequest.status.protection.displayText,
    '恢复前保护副本：D:\\备份\\保护副本。自动保留，不会自动删除。',
  )
  assert.deepEqual(
    await host.queryMaintenance({ operationId: 'op-1', generation: 3 }),
    byRequest,
  )
  assert.deepEqual(await host.queryMaintenance({ requestId: 'missing' }), {
    state: 'unknown',
  })
  assert.deepEqual(
    await host.queryMaintenance({ operationId: 'op-1', generation: 99 }),
    { state: 'unknown' },
  )
  assert.deepEqual(await host.cancelMaintenance({ requestId: 'req-1' }), {
    accepted: false,
    state: 'too_late',
  })
  assert.deepEqual(lookups, [
    { request_id: 'req-1' },
    { operation_id: 'op-1', generation: 3 },
    { request_id: 'missing' },
    { operation_id: 'op-1', generation: 99 },
    { request_id: 'req-1' },
  ])
  ok('query/cancel use requestId or operationId+generation without resending side effects')
}

// --- error / protection / reopen text --------------------------------------
{
  installApi({
    async query_maintenance() {
      return {
        state: 'found',
        status: baseStatus({
          phase: 'error',
          preview: null,
          protection: {
            display_text:
              '恢复前保护副本：D:\\保护\\副本。自动保留，不会自动删除。',
          },
          error: {
            code: 'REOPEN_FAILED',
            message: '资料已恢复，重新打开失败，请重启应用',
            committed: true,
            next_action: 'restart_app',
          },
        }),
      }
    },
  })
  const host = createBackupRestoreHost()
  const result = await host.queryMaintenance({ requestId: 'req-1' })
  assert.equal(result.status.phase, 'error')
  assert.equal(result.status.error.code, 'REOPEN_FAILED')
  assert.equal(result.status.error.committed, true)
  assert.equal(result.status.error.nextAction, 'restart_app')
  assert.equal(
    result.status.error.message,
    '资料已恢复，重新打开失败，请重启应用',
  )
  assert.match(result.status.protection.displayText, /自动保留，不会自动删除。$/)
  ok('reopen failure keeps exact text, committed flag and protection location')
}

// --- unavailable host / old host ------------------------------------------
{
  globalThis.window = {}
  const host = createBackupRestoreHost()
  await assert.rejects(
    () =>
      host.startBackup({
        requestId: 'req',
        targetId: 't',
        password: null,
        explicitPlaintext: true,
      }),
    /HOST_UNAVAILABLE/,
  )
  assert.deepEqual(await host.getStartupMaintenanceState(), { state: 'ready' })
  assert.deepEqual(await host.queryMaintenance({ requestId: 'req' }), {
    state: 'unavailable',
  })
  assert.deepEqual(await host.cancelMaintenance({ requestId: 'req' }), {
    accepted: false,
    state: 'unknown',
  })
  ok('missing/old host degrades without inventing success')
}


// --- WebDAV downloaded status through the real adapter ---------------------
{
  installApi({
    async query_maintenance() {
      return {
        state: 'found',
        status: {
          ...baseStatus({
            request_id: 'req-webdav-download',
            operation_id: 'op-webdav-download',
            generation: 4,
            phase: 'downloaded',
            preview: null,
            protection: null,
          }),
          selection: {
            selection_id: 'webdav-selection-1',
            display_name: 'kgm-backup-20261119T120000Z-' + 'a'.repeat(32) + '.kgmbackup',
            encrypted: true,
          },
        },
      }
    },
  })
  const host = createBackupRestoreHost()
  const result = await host.queryMaintenance({ requestId: 'req-webdav-download' })
  assert.equal(result.state, 'found')
  assert.equal(result.status.phase, 'downloaded')
  assert.deepEqual(result.status.selection, {
    selectionId: 'webdav-selection-1',
    displayName: 'kgm-backup-20261119T120000Z-' + 'a'.repeat(32) + '.kgmbackup',
    encrypted: true,
  })
  // Still opaque: no local path/credential leaks into the panel DTO.
  assert.equal('path' in result.status.selection, false)
  ok('real adapter maps the WebDAV downloaded selection hand-off')
}

// --- existing-shell wiring (source-level integration) ----------------------
{
  const fs = await import('node:fs')
  const path = await import('node:path')
  const { fileURLToPath } = await import('node:url')
  const d1Dir = path.dirname(fileURLToPath(import.meta.url))
  const read = (name) => fs.readFileSync(path.join(d1Dir, name), 'utf8')
  const app = read('App.vue')
  const settings = read('views/SettingsView.vue')
  const setup = read('views/SetupView.vue')
  const bridge = read('bridge.ts')
  const backupPanel = read('views/BackupRestorePanel.vue')

  assert.match(app, /<BackupRestorePanel/)
  assert.match(app, /:host="maintenanceHost"/)
  assert.match(app, /@busy="maintenanceBusy = \$event"/)
  assert.match(app, /@blocking="maintenanceBlocking = \$event"/)
  assert.match(app, /@recovered="onMaintenanceRecovered"/)
  assert.match(app, /completion\.target === 'webdav'/)
  assert.match(app, /WebDAV 备份操作已结束，请在备份状态中核对结果/)
  assert.match(app, /完整本地备份已创建/)
  assert.match(app, /workbench-open-detail/)
  assert.match(app, /@workbench-open-detail="handleWorkbenchOpenDetail"/)
  assert.match(app, /if \(maintenanceOpen\.value\) return/)
  assert.match(app, /backupPanelView\.value = 'webdav-backup'/)
  assert.doesNotMatch(app, /WebDAV 备份已创建/)
  assert.match(backupPanel, /showWorkbenchStatus === true/)
  assert.match(backupPanel, /是否已确认覆盖请以当前备份状态为准/)
  assert.doesNotMatch(backupPanel, /备份已完成并校验/)
  assert.match(app, /maintenanceLocked/)
  assert.match(app, /page_business_ready\?\.\(/)
  assert.match(app, /bootstrapInfo\.maintenance_notice/)
  assert.match(app, /maintenanceNotice\.value = bootstrapNotice/)
  assert.match(app, /data-d1="restore-notice"/)
  // Both P06 entries are wired to the same panel.
  assert.equal((app.match(/@open-maintenance="openMaintenance"/g) ?? []).length, 1)
  assert.match(app, /function openMaintenance\(\): void/)
  assert.match(app, /const draft = currentBlockingDraft\(\)/)
  assert.match(settings, /data-d1="settings-backup-embedded"/)
  assert.match(settings, /<slot name="backup-panel"/)
  assert.match(app, /<template #backup-panel>/)
  assert.match(app, /embedded/)
  assert.doesNotMatch(settings, /settings-open-backup-restore/)
  assert.match(setup, /data-d1="setup-restore"/)
  assert.match(setup, /从备份恢复/)
  assert.match(setup, /WebDAV/)
  assert.match(setup, /emit\('open-maintenance'\)/)
  assert.match(bridge, /export function createBackupRestoreHost/)
  assert.match(bridge, /page_business_ready\?:/)
  assert.match(bridge, /maintenance_notice\?: string/)
  const packageJson = JSON.parse(
    fs.readFileSync(path.join(d1Dir, '..', '..', 'package.json'), 'utf8'),
  )
  assert.match(packageJson.scripts['test:d1'], /d1\.backup-ui\.test\.mjs/)
  ok('existing shell wires both P06 entries, the business-ready ack and the new-page notice')
}


// --- real App.vue template render: notice must not replace the page chain ---
{
  const d1Dir = path.dirname(fileURLToPath(import.meta.url))
  const appSource = fs.readFileSync(path.join(d1Dir, 'App.vue'), 'utf8')
  const { descriptor } = parse(appSource)
  assert.ok(descriptor.template, 'App.vue template missing')
  const compiled = compileTemplate({
    source: descriptor.template.content,
    filename: 'App.vue',
    id: 'app-notice-test',
    compilerOptions: {
      mode: 'module',
      isTS: true,
      expressionPlugins: ['typescript'],
    },
  })
  assert.equal(compiled.errors.length, 0, String(compiled.errors))
  const js = ts.transpileModule(compiled.code, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2020,
    },
  }).outputText
  const stubs = new Map()
  const resolveComponent = (name) => {
    if (!stubs.has(name)) stubs.set(name, { __name: name })
    return stubs.get(name)
  }
  const Vue = { ...vue, resolveComponent }
  const module = { exports: {} }
  const require = createRequire(import.meta.url)
  new Function('require', 'module', 'exports', js)(
    (name) => (name === 'vue' ? Vue : require(name)),
    module,
    module.exports,
  )
  const render = module.exports.render
  assert.equal(typeof render, 'function')

  function vnodeNames(vnode, out = []) {
    if (!vnode || typeof vnode !== 'object') return out
    const type = vnode.type
    const name = typeof type === 'string' ? type : type?.__name || type?.name
    if (name) out.push(name)
    if (Array.isArray(vnode.children)) {
      for (const child of vnode.children) {
        if (child && typeof child === 'object') vnodeNames(child, out)
      }
    }
    return out
  }

  function hasDataD1(vnode, marker) {
    if (!vnode || typeof vnode !== 'object') return false
    if (vnode.props && vnode.props['data-d1'] === marker) return true
    if (Array.isArray(vnode.children)) {
      return vnode.children.some(
        (child) => child && typeof child === 'object' && hasDataD1(child, marker),
      )
    }
    return false
  }

  const base = {
    bootState: 'ready',
    bootError: '',
    maintenanceNotice: '',
    view: { name: 'workbench' },
    context: {},
    closeLocked: false,
  }
  const renderWith = (state) => {
    const ctx = new Proxy(state, {
      get: (target, key) => (key in target ? target[key] : () => undefined),
    })
    return render(ctx, [])
  }

  const notice = '恢复前保护副本：D:\保护\副本。自动保留，不会自动删除。'

  // A normal workbench remains rendered while the notice is visible.
  const workbench = vnodeNames(
    renderWith({ ...base, maintenanceNotice: notice }),
  )
  assert.ok(workbench.includes('el-alert'))
  assert.ok(workbench.includes('WorkbenchView'))
  assert.ok(!workbench.includes('SetupView'))
  assert.ok(!workbench.includes('el-result'))

  // No notice: the workbench is unchanged and no alert is invented.
  const noNotice = vnodeNames(renderWith(base))
  assert.ok(noNotice.includes('WorkbenchView'))
  assert.ok(!noNotice.includes('el-alert'))

  // Setup (first run) shows the notice and the setup view together.
  const setup = vnodeNames(
    renderWith({
      ...base,
      bootState: 'uninitialized',
      maintenanceNotice: notice,
      view: { name: 'setup' },
      context: null,
    }),
  )
  assert.ok(setup.includes('el-alert'))
  assert.ok(setup.includes('SetupView'))
  assert.ok(!setup.includes('WorkbenchView'))

  // Connecting/error keep their own branch and never render a stale notice.
  const connecting = renderWith({
    ...base,
    bootState: 'connecting',
    maintenanceNotice: notice,
  })
  assert.ok(hasDataD1(connecting, 'connecting'))
  assert.ok(!vnodeNames(connecting).includes('el-alert'))
  assert.ok(!vnodeNames(connecting).includes('WorkbenchView'))
  assert.ok(!vnodeNames(connecting).includes('SetupView'))

  const error = vnodeNames(
    renderWith({
      ...base,
      bootState: 'error',
      bootError: 'synthetic',
      maintenanceNotice: notice,
    }),
  )
  assert.ok(error.includes('el-result'))
  assert.ok(!error.includes('el-alert'))
  assert.ok(!error.includes('WorkbenchView'))

  ok('App.vue notice renders with the page chain, not instead of it')
}

// --- WebDAV bridge adapter -------------------------------------------------
{
  const calls = []
  installApi({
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
    async save_webdav_config(payload) {
      calls.push({ name: 'save', payload })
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
    async webdav_list_versions() {
      return {
        versions: [
          {
            name: 'kgm-backup-20261119T120000Z-' + 'a'.repeat(32) + '.kgmbackup',
            size: 2048,
            modified_at: 'Wed, 19 Nov 2026 12:00:00 GMT',
          },
        ],
        endpoint_fingerprint: 'fingerprint-1',
        config: { configured: true },
      }
    },
    async start_webdav_backup(payload) {
      calls.push({ name: 'backup', payload })
      return { request_id: payload.request_id, operation_id: 'op-wb', generation: 1 }
    },
    async start_webdav_download(payload) {
      calls.push({ name: 'download', payload })
      return { request_id: payload.request_id, operation_id: 'op-wd', generation: 2 }
    },
    async release_webdav_selection(payload) {
      calls.push({ name: 'release', payload })
      return { released: true }
    },
  })
  const { createWebdavHost } = await import('./backupMaintenance.ts')
  const webdav = createWebdavHost()
  const config = await webdav.getWebdavConfig()
  assert.deepEqual(config, {
    available: true,
    config: {
      configured: true,
      url: 'https://dav.example/backup/',
      username: 'teacher',
      passwordAvailable: true,
    },
  })
  const saved = await webdav.saveWebdavConfig({
    url: 'https://dav.example/backup/',
    username: 'teacher',
    password: 's3cret',
  })
  assert.equal(saved.ok, true)
  assert.deepEqual(calls[0], {
    name: 'save',
    payload: {
      url: 'https://dav.example/backup/',
      username: 'teacher',
      password: 's3cret',
    },
  })
  const versions = await webdav.listWebdavVersions()
  assert.equal(versions.endpointFingerprint, 'fingerprint-1')
  assert.equal(versions.versions[0].size, 2048)
  assert.equal(versions.versions[0].modifiedAt, 'Wed, 19 Nov 2026 12:00:00 GMT')

  const backup = await webdav.startWebdavBackup({
    requestId: 'req-wb',
    password: 'pw',
    explicitPlaintext: false,
  })
  assert.deepEqual(backup, {
    requestId: 'req-wb',
    operationId: 'op-wb',
    generation: 1,
  })
  assert.equal(calls.at(-1).payload.explicit_plaintext, false)
  assert.equal(calls.at(-1).payload.password, 'pw')

  // 2026-11-26 decision: an explicitly acknowledged plaintext WebDAV
  // package is carried through; the host still refuses it without the
  // acknowledgement, so the adapter never invents the flag on its own.
  await webdav.startWebdavBackup({
    requestId: 'req-wb-plain',
    password: null,
    explicitPlaintext: true,
  })
  assert.equal(calls.at(-1).payload.password, null)
  assert.equal(calls.at(-1).payload.explicit_plaintext, true)

  const download = await webdav.startWebdavDownload({
    requestId: 'req-wd',
    versionName: 'kgm-backup-20261119T120000Z-' + 'a'.repeat(32) + '.kgmbackup',
    endpointFingerprint: 'fingerprint-1',
  })
  assert.deepEqual(download, {
    requestId: 'req-wd',
    operationId: 'op-wd',
    generation: 2,
  })
  assert.equal(calls.at(-1).payload.endpoint_fingerprint, 'fingerprint-1')
  assert.deepEqual(await webdav.releaseWebdavSelection('sel-1'), {
    released: true,
  })
  assert.deepEqual(calls.at(-1), {
    name: 'release',
    payload: { selection_id: 'sel-1' },
  })
  ok('WebDAV adapter maps opaque DTOs and carries the explicit plaintext choice')
}

{
  installApi({
    async webdav_list_versions() {
      return {
        error: {
          code: 'WEBDAV_AUTH_FAILED',
          message: 'WebDAV 用户名或密码不正确，或没有访问权限',
        },
      }
    },
  })
  const { createWebdavHost, WebdavHostError } = await import('./backupMaintenance.ts')
  const webdav = createWebdavHost()
  await assert.rejects(
    () => webdav.listWebdavVersions(),
    (err) =>
      err instanceof WebdavHostError &&
      err.code === 'WEBDAV_AUTH_FAILED' &&
      /用户名或密码/.test(err.message),
  )
  ok('WebDAV host errors keep the coded teacher-facing message')
}

{
  globalThis.window = {}
  const { createWebdavHost } = await import('./backupMaintenance.ts')
  const webdav = createWebdavHost()
  assert.deepEqual(await webdav.getWebdavConfig(), {
    available: false,
    config: { configured: false, passwordAvailable: false },
  })
  await assert.rejects(
    () =>
      webdav.startWebdavBackup({ requestId: 'r', password: 'pw' }),
    (err) => err.code === 'WEBDAV_UNAVAILABLE',
  )
  assert.deepEqual(await webdav.releaseWebdavSelection('sel'), {
    released: false,
  })
  ok('missing WebDAV host degrades without inventing success')
}

{
  const calls = []
  installApi({
    async set_backup_schedule(payload) {
      calls.push(payload)
      return {
        ok: true,
        schedule: {
          enabled: payload.enabled,
          destination: payload.destination,
          local_time: payload.local_time,
          interval_hours: payload.interval_hours,
          interval_days: Math.max(1, Math.floor(payload.interval_hours / 24) || 1),
          folder_display: '合成备份',
          encrypted: payload.encrypted,
          include_ai_config:
            payload.encrypted === true && payload.include_ai_config === true,
          last_success: null,
          last_error: null,
        },
      }
    },
  })
  const { createBackupScheduleHost } = await import('./backupMaintenance.ts')
  const schedule = createBackupScheduleHost()
  const plain = await schedule.setBackupSchedule({
    enabled: true,
    destination: 'local',
    local_time: '09:15',
    interval_hours: 1,
    folder_id: 'folder-1',
    password: null,
    explicit_plaintext: true,
    include_ai_config: true,
  })
  assert.equal(calls[0].encrypted, false, 'plaintext is an explicit host mode')
  assert.equal(calls[0].explicit_plaintext, true)
  assert.equal(
    calls[0].include_ai_config,
    false,
    'a plaintext plan never asks for the AI key',
  )
  assert.equal(plain.encrypted, false, 'the read-back reflects the plaintext mode')
  const encrypted = await schedule.setBackupSchedule({
    enabled: true,
    destination: 'local',
    local_time: '09:15',
    interval_hours: 1,
    folder_id: 'folder-1',
    password: 'synthetic',
    explicit_plaintext: false,
    include_ai_config: true,
  })
  assert.equal(calls[1].encrypted, true, 'password mode is explicit too')
  assert.equal(calls[1].explicit_plaintext, false)
  assert.equal(calls[1].include_ai_config, true, 'encrypted opt-in is forwarded')
  assert.equal(encrypted.encrypted, true)
  assert.equal(encrypted.include_ai_config, true)
  ok('automatic schedule carries encryption and the portable AI opt-in')
}

{
  const { formatBackupDisplayDate } = await import('./backupMaintenance.ts')
  const rfc = 'Wed, 19 Nov 2026 12:00:00 GMT'
  const formatted = formatBackupDisplayDate(rfc)
  assert.doesNotMatch(formatted, /Wed|Nov/, 'no English weekday/month')
  assert.match(formatted, /月/, 'Chinese month marker is present')
  assert.match(formatted, /星期[一二三四五六日]/, 'full Chinese weekday is present')
  assert.match(formatted, /^\d{4}年\d{1,2}月\d{1,2}日星期[一二三四五六日] \d{2}:\d{2}$/)
  // Exact local-time string, including the requested Chinese weekday, built
  // from the same instant so the assertion is timezone-independent.
  const instant = new Date('2026-11-19T12:00:00Z')
  const weekdays = ['日', '一', '二', '三', '四', '五', '六']
  const pad = (value) => String(value).padStart(2, '0')
  const expected =
    `${instant.getFullYear()}年${instant.getMonth() + 1}月${instant.getDate()}日` +
    `星期${weekdays[instant.getDay()]} ${pad(instant.getHours())}:${pad(instant.getMinutes())}`
  assert.equal(formatted, expected)
  // The same instant as an ISO value and as the schedule store's naive UTC
  // text must display identically (never as a different local clock time).
  assert.equal(formatBackupDisplayDate('2026-11-19T12:00:00Z'), formatted)
  assert.equal(formatBackupDisplayDate('2026-11-19 12:00:00'), formatted)
  assert.equal(formatBackupDisplayDate(''), '')
  assert.equal(formatBackupDisplayDate(null), '')
  assert.equal(formatBackupDisplayDate('not-a-date'), 'not-a-date')
  ok('backup version/preview dates use zh-CN month, weekday and local time')
}

// --- WD1 batch 06 read-only backup continuity bridge -----------------------
{
  const calls = []
  const raw = {
    available: true,
    state: 'uncovered',
    local_change_seq: 7,
    covered_change_seq: null,
    has_unuploaded_changes: true,
    confirmed_upload_at: null,
    adopted_at: null,
    upload_unknown: false,
    uploading: false,
    restore_pending: false,
    config_pending: false,
    last_local_backup_at: null,
    last_plan_success_at: null,
    last_failure: null,
    reasons: ['CONTINUITY_LEDGER_MISSING'],
  }
  installApi({
    async get_backup_continuity_status() {
      calls.push('primary')
      return raw
    },
    async get_continuity_status() {
      calls.push('legacy')
      return { ...raw, state: 'unknown' }
    },
    async start_backup() {
      calls.push('start_backup')
      return {}
    },
    async start_webdav_backup() {
      calls.push('start_webdav_backup')
      return {}
    },
    async save_webdav_config() {
      calls.push('save_webdav_config')
      return {}
    },
    async webdav_list_versions() {
      calls.push('webdav_list_versions')
      return { versions: [] }
    },
  })
  const host = createBackupRestoreHost()
  assert.equal(typeof host.getBackupContinuityStatus, 'function')
  assert.equal(await host.getBackupContinuityStatus(), raw)
  assert.deepEqual(calls, ['primary'], 'only the primary read method is called')

  const legacyCalls = []
  installApi({
    async get_continuity_status() {
      legacyCalls.push('legacy')
      return { ...raw, state: 'uncovered' }
    },
    async start_backup() {
      legacyCalls.push('write')
      return {}
    },
  })
  const legacyHost = createBackupRestoreHost()
  const legacy = await legacyHost.getBackupContinuityStatus()
  assert.equal(legacy.state, 'uncovered')
  assert.deepEqual(legacyCalls, ['legacy'], 'legacy read name is a read-only fallback')

  const oldCalls = []
  installApi({
    async start_backup(payload) {
      oldCalls.push('start_backup')
      return { request_id: payload.request_id, operation_id: 'op-old', generation: 1 }
    },
  })
  const oldHost = createBackupRestoreHost()
  const missing = await oldHost.getBackupContinuityStatus()
  assert.equal(missing.available, false)
  assert.equal(missing.state, 'unavailable')
  assert.deepEqual(missing.reasons, ['CONTINUITY_BRIDGE_UNAVAILABLE'])
  const started = await oldHost.startBackup({
    requestId: 'req-old',
    targetId: 'target-1',
    password: null,
    explicitPlaintext: true,
  })
  assert.equal(started.operationId, 'op-old')
  assert.deepEqual(oldCalls, ['start_backup'], 'old host original backup path stays usable')
  ok('continuity read bridge is read-only, allowlisted and preserves old-host backup/restore')
}

// --- WD1 batch 06-R1 continuity normalization and presentation -------------
{
  const {
    BACKUP_UNSAVED_INPUT_NOTICE,
    createBackupContinuityHost,
    describeBackupContinuity,
    formatBackupDisplayDate,
    normalizeBackupContinuityStatus,
    resolveBackupContinuityHost,
  } = await import('./backupMaintenance.ts')
  const longText = 'LONG_SENTINEL_' + 'x'.repeat(12000)
  const sentinels = [
    'SENTINEL_DEVICE',
    'SENTINEL_GENERATION',
    'SENTINEL_TARGET',
    'SENTINEL_ACCOUNT',
    'SENTINEL_PATH',
    'SENTINEL_RAW_ERROR',
    'LONG_SENTINEL_',
  ]
  const coveredRaw = () => ({
    available: true,
    state: 'covered',
    local_change_seq: 7,
    covered_change_seq: 7,
    has_unuploaded_changes: false,
    confirmed_upload_at: '2026-12-31T12:00:00Z',
    adopted_at: '2026-12-30T08:30:00Z',
    upload_unknown: false,
    uploading: false,
    restore_pending: false,
    config_pending: false,
    last_local_backup_at: '2026-12-31T11:00:00Z',
    last_plan_success_at: '2026-12-31T02:00:00+00:00',
    last_failure: null,
    reasons: [],
    device_id: 'SENTINEL_DEVICE',
    generation: 'SENTINEL_GENERATION',
    target: 'SENTINEL_TARGET',
    account: 'SENTINEL_ACCOUNT',
    path: 'C:/SENTINEL_PATH',
    raw_error: 'SENTINEL_RAW_ERROR ' + longText,
  })
  const view = normalizeBackupContinuityStatus(coveredRaw())
  assert.equal(view.available, true)
  assert.equal(view.state, 'covered')
  assert.equal(view.targetProofCurrent, true)
  assert.equal(view.localChangeSeq, 7)
  assert.equal(view.coveredChangeSeq, 7)
  assert.equal(view.hasUnuploadedChanges, false)
  assert.equal(view.confirmedUploadAt, formatBackupDisplayDate('2026-12-31T12:00:00Z'))
  assert.equal(view.adoptedAt, formatBackupDisplayDate('2026-12-30T08:30:00Z'))
  assert.equal(view.lastLocalBackupAt, formatBackupDisplayDate('2026-12-31T11:00:00Z'))
  assert.equal(view.lastPlanSuccessAt, formatBackupDisplayDate('2026-12-31T02:00:00+00:00'))
  assert.equal(view.historicalConfirmedUploadAt, null)
  assert.equal(view.historicalAdoptedAt, null)
  const presented = describeBackupContinuity(view)
  assert.equal(presented.tone, 'success')
  assert.equal(presented.headline, '本机已保存内容已备份到此 WebDAV 目标')
  const presentedText = [presented.headline, presented.detail, ...presented.facts].join(' ')
  assert.doesNotMatch(presentedText, /同步|远端最新/)
  assert.match(presented.facts.join('\n'), /本机保存位置：7；目标确认位置：7/)
  assert.match(presented.facts.join('\n'), /最近确认上传：/)
  assert.match(presented.facts.join('\n'), /可信采用：/)
  assert.match(presented.facts.join('\n'), /本地备份成功：/)
  assert.match(presented.facts.join('\n'), /自动计划成功：/)
  assert.equal(presented.facts.join('\n').includes('2026-12-31T12:00:00Z'), false)
  assert.equal(presented.facts.join('\n').includes('GMT'), false)
  assert.doesNotMatch(BACKUP_UNSAVED_INPUT_NOTICE, /已上传|已覆盖/)
  assert.match(BACKUP_UNSAVED_INPUT_NOTICE, /未保存输入不会进入备份/)
  assert.match(BACKUP_UNSAVED_INPUT_NOTICE, /未保存保护/)
  assert.equal(presented.unsavedNotice, BACKUP_UNSAVED_INPUT_NOTICE)
  const renderedRaw = JSON.stringify({ view, presented })
  for (const sentinel of sentinels) {
    assert.equal(renderedRaw.includes(sentinel), false, `sentinels must be dropped: ${sentinel}`)
  }

  // Adoption-only success is allowed; adoption is never labelled as an upload.
  const adoptedOnlyView = normalizeBackupContinuityStatus({
    ...coveredRaw(),
    confirmed_upload_at: null,
    adopted_at: '2026-12-30T08:30:00Z',
  })
  assert.equal(adoptedOnlyView.state, 'covered')
  assert.equal(adoptedOnlyView.targetProofCurrent, true)
  const adoptedOnly = describeBackupContinuity(adoptedOnlyView)
  assert.equal(adoptedOnly.tone, 'success')
  assert.match(adoptedOnly.facts.join('\n'), /可信采用：/)
  assert.equal(adoptedOnly.facts.join('\n').includes('最近确认上传'), false)
  assert.equal(adoptedOnly.headline.includes('采用'), false)

  // Valid timezone formats work; missing timezone/invalid date drop the time
  // and therefore cannot support covered success.
  const noTimezone = normalizeBackupContinuityStatus({
    ...coveredRaw(),
    confirmed_upload_at: '2026-12-31 12:00:00',
    adopted_at: null,
  })
  assert.equal(noTimezone.state, 'unknown')
  assert.equal(noTimezone.targetProofCurrent, false)
  assert.equal(noTimezone.confirmedUploadAt, null)
  assert.notEqual(describeBackupContinuity(noTimezone).tone, 'success')

  // Local folder + plan success do not clear unconfirmed saved changes; times
  // remain distinct and N/K are save positions.
  const unuploaded = normalizeBackupContinuityStatus({
    ...coveredRaw(),
    state: 'unuploaded',
    local_change_seq: 8,
    covered_change_seq: 7,
    has_unuploaded_changes: true,
    confirmed_upload_at: '2026-12-31T12:05:00Z',
    adopted_at: '2026-12-31T12:06:00Z',
    last_local_backup_at: '2026-12-31T12:07:00Z',
    last_plan_success_at: '2026-12-31T12:08:00+00:00',
  })
  assert.equal(unuploaded.state, 'unuploaded')
  assert.equal(unuploaded.targetProofCurrent, true)
  assert.equal(unuploaded.coveredChangeSeq, 7)
  const unuploadedView = describeBackupContinuity(unuploaded)
  assert.equal(unuploadedView.tone, 'warning')
  assert.equal(unuploadedView.headline, '有已保存修改未获确认')
  const unuploadedText = [unuploadedView.headline, unuploadedView.detail, ...unuploadedView.facts].join(' ')
  assert.equal(unuploadedText.includes('未上传'), false)
  assert.equal(unuploadedText.includes('尚未上传'), false)
  assert.match(unuploadedView.facts.join('\n'), /本机保存位置：8；目标确认位置：7/)
  assert.match(unuploadedView.facts.join('\n'), /最近确认上传：/)
  assert.match(unuploadedView.facts.join('\n'), /可信采用：/)
  assert.match(unuploadedView.facts.join('\n'), /本地备份成功：/)
  assert.match(unuploadedView.facts.join('\n'), /自动计划成功：/)
  assert.notEqual(
    formatBackupDisplayDate('2026-12-31T12:05:00Z'),
    formatBackupDisplayDate('2026-12-31T12:06:00Z'),
  )

  // Plain uncovered target: no confirmed position/current upload claim.
  const uncoveredView = normalizeBackupContinuityStatus({
    ...coveredRaw(),
    state: 'uncovered',
    local_change_seq: 6,
    covered_change_seq: null,
    has_unuploaded_changes: true,
    confirmed_upload_at: null,
    adopted_at: null,
    last_local_backup_at: null,
    last_plan_success_at: null,
  })
  assert.equal(uncoveredView.state, 'uncovered')
  assert.equal(uncoveredView.targetProofCurrent, true)
  assert.equal(uncoveredView.coveredChangeSeq, null)
  const uncoveredText = describeBackupContinuity(uncoveredView)
  assert.equal(uncoveredText.tone, 'warning')
  assert.equal(uncoveredText.headline, '当前 WebDAV 目标尚无确认覆盖')
  assert.equal(uncoveredText.facts.join('\n').includes('目标确认位置'), false)
  assert.match(uncoveredText.facts.join('\n'), /本机保存位置：6/)

  // Size-only / unknown upload: pending is not "definitely unuploaded"; the
  // last confirmed baseline stays a fact, without any covered success claim.
  const plainView = normalizeBackupContinuityStatus({
    ...coveredRaw(),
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
  })
  assert.equal(plainView.state, 'unknown')
  assert.equal(plainView.targetProofCurrent, true)
  assert.equal(plainView.coveredChangeSeq, 6)
  assert.equal(plainView.confirmedUploadAt, formatBackupDisplayDate('2026-12-31T12:00:00Z'))
  const plain = describeBackupContinuity(plainView)
  assert.equal(plain.tone, 'warning')
  assert.match(plain.headline, /待核对/)
  assert.match(plain.detail, /有已保存修改未获确认/)
  assert.match(plain.detail, /上传结果待核对/)
  const plainText = [plain.headline, plain.detail, ...plain.facts].join(' ')
  assert.equal(plainText.includes('未上传'), false)
  assert.equal(plainText.includes('尚未上传'), false)
  assert.equal(plainText.includes('已备份到'), false)
  assert.match(plain.facts.join('\n'), /本机保存位置：7；目标确认位置：6/)
  assert.match(plain.facts.join('\n'), /最近确认上传：/)
  assert.match(plain.facts.join('\n'), /仅确认文件大小/)
  assert.equal(JSON.stringify(plain).includes('BACKUP_UPLOAD_SIZE_ONLY'), false)

  // Adapter resolver only reads the allowlisted status endpoints.
  const readCalls = []
  installApi({
    async get_continuity_status() {
      readCalls.push('read')
      return coveredRaw()
    },
    async start_webdav_backup() {
      readCalls.push('write')
      return {}
    },
  })
  const adapter = createBackupContinuityHost()
  assert.equal((await adapter.getBackupContinuityStatus()).state, 'covered')
  assert.deepEqual(readCalls, ['read'])
  const fakeHost = {
    async getBackupContinuityStatus() {
      return { available: true, state: 'unconfigured' }
    },
  }
  assert.equal(resolveBackupContinuityHost(fakeHost), fakeHost)
  const resolvedFromBridge = resolveBackupContinuityHost({
    getStartupMaintenanceState: async () => ({ state: 'ready' }),
  })
  assert.ok(resolvedFromBridge)
  globalThis.window = {}
  assert.equal(resolveBackupContinuityHost({}), null)
  const missingAdapter = await createBackupContinuityHost().getBackupContinuityStatus()
  assert.equal(missingAdapter.available, false)
  assert.deepEqual(missingAdapter.reasons, ['CONTINUITY_BRIDGE_UNAVAILABLE'])
  ok('status view requires complete proof, localizes times, separates facts and drops raw fields')
}

// --- WD1 batch 06-R1 conservative states, historical attribution, faults ----
{
  const {
    describeBackupContinuity,
    formatBackupDisplayDate,
    normalizeBackupContinuityStatus,
  } = await import('./backupMaintenance.ts')
  const base = () => ({
    available: true,
    state: 'covered',
    local_change_seq: 8,
    covered_change_seq: 8,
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
  })
  const longText = 'UNKNOWN_' + 'z'.repeat(20000)
  const positiveHeadline = '本机已保存内容已备份到当前 WebDAV 目标'
  const assertNotSuccess = (raw, expected, label) => {
    const view = normalizeBackupContinuityStatus(raw)
    const p = describeBackupContinuity(view)
    assert.notEqual(p.tone, 'success', `${label}: no success tone`)
    assert.notEqual(p.headline, positiveHeadline, `${label}: no covered headline`)
    const text = [p.headline, p.detail, ...p.facts].join(' ')
    assert.equal(text.includes('已备份到'), false, `${label}: no covered claim`)
    assert.equal(text.includes('已覆盖'), false, `${label}: no covered phrase`)
    assert.doesNotMatch(text, /同步|远端最新/, label)
    if (expected.state) assert.equal(view.state, expected.state, label)
    if (expected.targetProof !== undefined) {
      assert.equal(view.targetProofCurrent, expected.targetProof, label)
    }
    if (expected.coveredSeq !== undefined) {
      assert.equal(view.coveredChangeSeq, expected.coveredSeq, label)
    }
    if (expected.headline) assert.match(p.headline, expected.headline, label)
    if (expected.detail) assert.match(p.detail, expected.detail, label)
    if (expected.fact) assert.match(p.facts.join('\n'), expected.fact, label)
    if (expected.notFact) {
      assert.equal(p.facts.join('\n').includes(expected.notFact), false, label)
    }
    const serialized = JSON.stringify({ view, p })
    assert.equal(serialized.includes(longText), false, `${label}: long text dropped`)
    assert.equal(serialized.includes('CONTINUITY_RAW_'), false, `${label}: raw code dropped`)
    return { view, p, text }
  }

  // Missing proof/timestamps/bad flags/failure/error/inconsistent fields/K>N
  // must never show success or carry a current confirmed position.
  assertNotSuccess(
    { ...base(), confirmed_upload_at: null, adopted_at: null },
    { state: 'unknown', targetProof: false, coveredSeq: null, headline: /待核对/, detail: /缺少有效的确认时间/ },
    'missing proof',
  )
  assertNotSuccess(
    { ...base(), confirmed_upload_at: undefined, adopted_at: undefined },
    { state: 'unknown', targetProof: false, coveredSeq: null, headline: /待核对/, detail: /缺少有效的确认时间/ },
    'missing dates',
  )
  assertNotSuccess(
    { ...base(), confirmed_upload_at: '2026-02-29T25:54:09+08:00' },
    { state: 'unknown', targetProof: false, coveredSeq: null, headline: /待核对/, detail: /确认时间无效/ },
    'corrupt proof time',
  )
  assertNotSuccess(
    { ...base(), upload_unknown: undefined },
    { state: 'unknown', targetProof: false, coveredSeq: null, headline: /待核对/, detail: /不完整/ },
    'missing boolean',
  )
  assertNotSuccess(
    { ...base(), last_failure: { at: '2026-12-31T12:10:00Z', code: 'CONTINUITY_RAW_SECRET' } },
    { state: 'unknown', targetProof: false, coveredSeq: null, headline: /待核对/, fact: /最近失败：/ },
    'non-empty failure',
  )
  assertNotSuccess(
    { ...base(), error: { code: 'CONTINUITY_LEDGER_UNAVAILABLE', message: longText } },
    { state: 'ledger_unavailable', targetProof: false, coveredSeq: null, headline: /覆盖记录不可读/ },
    'error object',
  )
  assertNotSuccess(
    { ...base(), reasons: ['CONTINUITY_LEDGER_CORRUPT'] },
    { state: 'ledger_corrupt', targetProof: false, coveredSeq: null, headline: /覆盖记录损坏/ },
    'corrupt reason among success fields',
  )
  const kGreater = assertNotSuccess(
    { ...base(), local_change_seq: 6, covered_change_seq: 8 },
    { state: 'unknown', targetProof: false, coveredSeq: null, headline: /待核对/, detail: /不一致/ },
    'K greater than local',
  )
  assert.equal(kGreater.p.facts.join('\n').includes('目标确认位置'), false)
  assert.equal(kGreater.p.facts.join('\n').includes('确认位置：8'), false)
  assertNotSuccess(
    { ...base(), last_failure: { at: longText, code: longText }, reasons: [longText] },
    { state: 'unknown', targetProof: false, coveredSeq: null, headline: /待核对/, fact: /最近失败：/ },
    'garbage failure and reason',
  )
  assertNotSuccess(
    { ...base(), state: longText },
    { state: 'unknown', targetProof: false, coveredSeq: null, headline: /待核对/ },
    'garbage state',
  )
  assertNotSuccess(
    { ...base(), state: 'covered', local_change_seq: 7, covered_change_seq: 7, has_unuploaded_changes: true },
    { state: 'unknown', targetProof: false, coveredSeq: null, headline: /待核对/, detail: /不完整/ },
    'contradictory covered booleans',
  )
  assertNotSuccess(
    { ...base(), state: 'unuploaded', local_change_seq: 8, covered_change_seq: 7, has_unuploaded_changes: true, upload_unknown: true },
    { state: 'unknown', targetProof: false, coveredSeq: null, headline: /待核对/ },
    'contradictory unuploaded unknown upload',
  )

  // Real cleared/absent-like history: old time is historical, never current;
  // unrelated local/plan success stays visible; no affirmative unuploaded copy.
  const unconfigured = assertNotSuccess(
    {
      ...base(),
      state: 'unconfigured',
      covered_change_seq: null,
      has_unuploaded_changes: true,
      confirmed_upload_at: '2026-12-31T12:04:59Z',
      last_local_backup_at: '2026-12-31T11:00:00Z',
      last_plan_success_at: '2026-12-31T02:00:00Z',
      reasons: ['CONTINUITY_TARGET_UNCONFIGURED'],
    },
    {
      state: 'unconfigured',
      targetProof: false,
      coveredSeq: null,
      headline: /尚未配置 WebDAV 目标/,
      fact: /此前记录：确认上传 /,
      notFact: '最近确认上传',
    },
    'cleared/unconfigured historical time',
  )
  assert.equal(unconfigured.view.confirmedUploadAt, null)
  assert.equal(
    unconfigured.view.historicalConfirmedUploadAt,
    formatBackupDisplayDate('2026-12-31T12:04:59Z'),
  )
  const unconfiguredFacts = unconfigured.p.facts.join('\n')
  assert.equal(unconfiguredFacts.includes('目标确认位置'), false)
  assert.match(unconfiguredFacts, /本机保存位置：8/)
  assert.match(unconfiguredFacts, /本地备份成功：/)
  assert.match(unconfiguredFacts, /自动计划成功：/)
  assert.equal(unconfigured.text.includes('未上传'), false)
  assert.equal(unconfigured.text.includes('尚未上传'), false)

  const unreadable = assertNotSuccess(
    {
      ...base(),
      state: 'unknown',
      covered_change_seq: null,
      has_unuploaded_changes: true,
      confirmed_upload_at: '2026-12-31T12:04:59Z',
      reasons: ['CONTINUITY_TARGET_UNVERIFIED'],
    },
    {
      state: 'unknown',
      targetProof: false,
      coveredSeq: null,
      headline: /待核对/,
      fact: /此前记录：确认上传 /,
      notFact: '最近确认上传',
    },
    'unreadable target historical time',
  )
  assert.equal(unreadable.p.facts.join('\n').includes('目标确认位置'), false)
  assert.match(unreadable.p.detail, /目标尚未核对/)
  assert.equal(unreadable.text.includes('未上传'), false)

  const configuration = assertNotSuccess(
    {
      ...base(),
      config_pending: true,
      confirmed_upload_at: '2026-12-31T12:07:00Z',
      adopted_at: '2026-12-31T12:07:00Z',
    },
    {
      state: 'config_pending',
      targetProof: false,
      coveredSeq: null,
      headline: /配置保存尚未确认/,
      fact: /此前记录：确认上传 /,
      notFact: '目标确认位置',
    },
    'config pending isolates old proof',
  )
  assert.equal(configuration.view.confirmedUploadAt, null)
  assert.equal(configuration.view.adoptedAt, null)
  assert.match(configuration.p.facts.join('\n'), /本地备份成功：/)
  assert.match(configuration.p.facts.join('\n'), /自动计划成功：/)

  const restorePending = assertNotSuccess(
    {
      ...base(),
      restore_pending: true,
      covered_change_seq: null,
      has_unuploaded_changes: null,
      confirmed_upload_at: null,
    },
    { state: 'restore_pending', targetProof: false, coveredSeq: null, headline: /恢复尚未确认完成/ },
    'restore pending',
  )
  assert.equal(restorePending.p.facts.join('\n').includes('目标确认位置'), false)

  const archiveUnverified = assertNotSuccess(
    {
      ...base(),
      state: 'unknown',
      covered_change_seq: null,
      confirmed_upload_at: '2026-12-31T12:04:59Z',
      reasons: ['CONTINUITY_ARCHIVE_UNVERIFIED'],
    },
    {
      state: 'unknown',
      targetProof: false,
      coveredSeq: null,
      headline: /待核对/,
      detail: /档案或资源尚未核对完整/,
      notFact: '最近确认上传',
    },
    'archive unverified historical time',
  )
  assert.match(archiveUnverified.p.facts.join('\n'), /此前记录：确认上传 /)

  // A failed refresh only keeps explicitly historical facts; it never keeps
  // the old green state, current K or covered wording.
  const goodView = normalizeBackupContinuityStatus({
    ...base(),
    confirmed_upload_at: '2026-12-31T12:07:00Z',
    last_local_backup_at: '2026-12-31T12:06:00Z',
    last_plan_success_at: '2026-12-31T12:07:05Z',
  })
  const failedRefresh = describeBackupContinuity(goodView, { readFailed: true })
  assert.equal(failedRefresh.tone, 'warning')
  assert.equal(failedRefresh.headline, '状态读取失败，当前待核对')
  const failedText = [failedRefresh.headline, failedRefresh.detail, ...failedRefresh.facts].join(' ')
  assert.equal(failedText.includes('已备份到'), false)
  assert.equal(failedText.includes('已覆盖'), false)
  assert.equal(failedText.includes('目标确认位置'), false)
  assert.equal(failedText.includes('本机保存位置'), false)
  assert.match(failedRefresh.facts.join('\n'), /^上次读取：/)
  assert.match(failedRefresh.facts.join('\n'), /确认上传 /)
  assert.match(failedRefresh.facts.join('\n'), /本地备份成功 /)
  assert.match(failedRefresh.facts.join('\n'), /自动计划成功 /)
  const failedInitial = describeBackupContinuity(
    normalizeBackupContinuityStatus(null),
    { readFailed: true },
  )
  assert.equal(failedInitial.tone, 'warning')
  assert.equal(failedInitial.headline, '暂时无法读取备份状态')
  assert.equal(failedInitial.facts.length, 0)
  ok('historical/fault/pending/contradictory states never inherit current proof or green')
}

// --- WD4 workbench bridge adapter contract --------------------------------
{
  const calls = []
  const rawStatus = {
    available: true,
    configured: true,
    consented: true,
    empty_root_confirmed: true,
    has_trusted_base: true,
    main_status: 'covered',
    scope_code: 'scope_0123456789abcdef01234567',
    view_revision: 'rev_0123456789abcdef',
    check_id: 'check0123456789abcdef',
    actions: {
      manual_check: { available: true },
      target_consent: { available: true, binding: 'abcdefgh_12345678' },
      empty_target_root: { available: false, binding: null },
    },
  }
  installApi({
    async get_backup_workbench_status() {
      calls.push(['status'])
      return rawStatus
    },
    async set_backup_workbench_unsaved_input(payload) {
      calls.push(['unsaved', payload])
      return { ok: true, accepted: true, unsaved_input: payload.unsaved_input, seq: payload.seq }
    },
    async start_backup_workbench_check(payload) {
      calls.push(['check', payload])
      return { ok: true, accepted: true, check_id: 'check12345678', state: 'checking' }
    },
    async confirm_backup_workbench_target_consent(payload) {
      calls.push(['consent', payload])
      return { ok: true, consented: true }
    },
    async confirm_backup_workbench_empty_target_root(payload) {
      calls.push(['empty', payload])
      return { ok: true, empty_root_confirmed: true }
    },
  })
  const host = createBackupRestoreHost()
  assert.equal((await host.getBackupWorkbenchStatus()).main_status, 'covered')
  assert.deepEqual(
    await host.setBackupWorkbenchUnsavedInput({
      seq: 2,
      unsavedInput: true,
      pageTicket: 'ticket-1',
    }),
    { ok: true, accepted: true, unsaved_input: true, seq: 2 },
  )
  assert.equal((await host.startBackupWorkbenchCheck()).check_id, 'check12345678')
  assert.deepEqual(
    await host.confirmBackupWorkbenchTargetConsent({
      confirmed: true,
      binding: 'abcdefgh_12345678',
    }),
    { ok: true, consented: true },
  )
  assert.deepEqual(
    await host.confirmBackupWorkbenchEmptyTargetRoot({
      confirmed: true,
      binding: 'zzzzzzzz_12345678',
    }),
    { ok: true, empty_root_confirmed: true },
  )
  assert.deepEqual(calls, [
    ['status'],
    ['unsaved', { seq: 2, unsaved_input: true, page_ticket: 'ticket-1' }],
    ['check', {}],
    ['consent', { confirmed: true, binding: 'abcdefgh_12345678' }],
    ['empty', { confirmed: true, binding: 'zzzzzzzz_12345678' }],
  ])

  installApi({})
  const oldHost = createBackupRestoreHost()
  const missing = await oldHost.getBackupWorkbenchStatus()
  assert.equal(missing.available, false)
  assert.equal(missing.error.code, 'HOST_CORE_UNAVAILABLE')
  assert.equal((await oldHost.startBackupWorkbenchCheck()).ok, false)
  assert.equal(
    (await oldHost.confirmBackupWorkbenchTargetConsent({
      confirmed: true,
      binding: 'abcdefgh_12345678',
    })).ok,
    false,
  )
  ok('workbench bridge uses closed snake_case payloads and degrades safely on old hosts')
}

console.log(`OK B2 backup host adapter (${passed} groups)`)
