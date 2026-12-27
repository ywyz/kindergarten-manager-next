/**
 * B2 backup/restore UI contract and pure state helpers.
 *
 * This module is intentionally UI-facing: the real native file chooser, file
 * handles, page ticket, session and core/runtime maintenance engine live in
 * the host adapter owned by the integrating session.  The panel never sees a
 * path, PID, command or URL; it only receives opaque request/operation ids and
 * display-safe DTOs.
 */
import { isWebRuntime } from './runtime.ts'

export type MaintenanceKind = 'backup' | 'restore'

/**
 * Display-only Chinese local time for a backup timestamp.  The host keeps the
 * raw value for identity/requests (remote modified time, manifest created_at,
 * schedule last_success); this only formats what the page shows.  A naive
 * "YYYY-MM-DD HH:MM:SS" value from the schedule store is UTC, so it is parsed
 * as UTC instead of being mistaken for local wall-clock time.
 */
const BACKUP_DATE_FORMATTER = new Intl.DateTimeFormat('zh-CN', {
  year: 'numeric',
  month: 'numeric',
  day: 'numeric',
  weekday: 'long',
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23',
})

export function formatBackupDisplayDate(value?: string | null): string {
  if (typeof value !== 'string') return ''
  const text = value.trim()
  if (!text) return ''
  const instant = parseBackupInstant(text)
  return instant === null ? text : BACKUP_DATE_FORMATTER.format(instant)
}

function parseBackupInstant(text: string): Date | null {
  const naive = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})(?::(\d{2}))?(?:\.\d+)?$/.exec(
    text,
  )
  if (naive !== null) {
    const [, year, month, day, hour, minute, second] = naive
    const utc = Date.UTC(
      Number(year),
      Number(month) - 1,
      Number(day),
      Number(hour),
      Number(minute),
      Number(second ?? 0),
    )
    return Number.isFinite(utc) ? new Date(utc) : null
  }
  const parsed = Date.parse(text)
  return Number.isNaN(parsed) ? null : new Date(parsed)
}

export interface BackupScheduleView {
  enabled: boolean
  destination: 'local' | 'webdav' | 'nextcloud'
  local_time: string
  /** Authoritative interval in whole hours (2026-11-29). */
  interval_hours: number
  /** Legacy mirror derived from hours; kept for an older host. */
  interval_days: number
  folder_display?: string
  encrypted: boolean
  /** Opt-in: every encrypted automatic point carries AI config + provider key. */
  include_ai_config: boolean
  last_success?: string | null
  last_error?: string | null
}

export interface BackupScheduleSaveInput {
  enabled: boolean
  destination: 'local' | 'webdav' | 'nextcloud'
  local_time: string
  interval_hours: number
  folder_id?: string | null
  password?: string | null
  explicit_plaintext?: boolean
  include_ai_config?: boolean
}

export interface BackupScheduleFolder {
  folderId: string
  displayName: string
}

export interface BackupScheduleHost {
  getBackupSchedule(): Promise<BackupScheduleView>
  setBackupSchedule(input: BackupScheduleSaveInput): Promise<BackupScheduleView>
  chooseBackupScheduleFolder(): Promise<BackupScheduleFolder>
}

export type MaintenancePhase =
  | 'idle'
  | 'selecting'
  | 'password'
  | 'creating'
  | 'verifying'
  | 'downloading'
  | 'downloaded'
  | 'preview'
  | 'waiting'
  | 'protection'
  | 'switching'
  | 'reopening'
  | 'completed'
  | 'cancelled'
  | 'error'
  | 'recovery_required'

export interface MaintenanceRequestRef {
  requestId: string
}

export interface MaintenanceOperationRef {
  requestId: string
  operationId: string
  generation: number
}

/** Query/cancel accepts either the original request key or the active ref. */
export type MaintenanceLookupRef =
  | MaintenanceRequestRef
  | { operationId: string; generation: number }

export interface BackupTargetSelection {
  targetId: string
  displayName: string
}

export interface RestoreSelection {
  selectionId: string
  displayName: string
  encrypted: boolean
}

export interface BackupStartInput extends MaintenanceRequestRef {
  targetId: string
  password: string | null
  explicitPlaintext: boolean
  /**
   * Opt-in: carry the AI configuration **and** the provider key into this
   * (password-encrypted) backup.  Defaults off; the host refuses it for a
   * plaintext package and never returns the key.
   */
  includeAiConfig?: boolean
}

export interface RestoreVerifyInput extends MaintenanceRequestRef {
  selectionId: string
  password: string | null
}

export interface RestoreConfirmInput extends MaintenanceRequestRef {
  operationId: string
  generation: number
  confirmationToken: string
}

export interface MaintenanceProgress {
  stage: string
  message?: string
  done?: number
  total?: number
  indeterminate?: boolean
}

export interface RestorePreviewView {
  displayName: string
  createdAt: string
  appVersion: string
  formatVersion: number
  dbRevision: string
  /** Opaque token bound to this operation/snapshot; never a path. */
  confirmationToken: string
  profileLabel?: string
  classLabel?: string
  termLabel?: string
  counts: {
    plans: number
    observations: number
    photos: number
    others?: number
  }
  credentialAvailability: 'available' | 'needs_reentry' | 'unknown'
  /** The encrypted package carries an opted-in AI key that will be re-sealed. */
  credentialPortable: boolean
}

export interface MaintenanceErrorView {
  code: string
  message: string
  committed: boolean
  nextAction:
    | 'retry_password'
    | 'retry_start'
    | 'retry_verify'
    | 'retry'
    | 'restart_app'
    | 'contact_support'
}

export interface MaintenanceStatus {
  requestId: string
  operationId: string | null
  generation: number
  kind: MaintenanceKind
  phase: MaintenancePhase
  progress?: MaintenanceProgress
  preview?: RestorePreviewView
  protection?: { displayText: string }
  error?: MaintenanceErrorView
  cancelRequested?: boolean
  stale?: boolean
  /** Restore only: host has reopened the new data and the UI may continue. */
  reopened?: boolean
  /** WebDAV download: private staging selection handed to this panel. */
  selection?: RestoreSelection
}

export interface MaintenanceCompletion {
  kind: MaintenanceKind
  requestId: string
  operationId: string | null
  committed: boolean
  reopened: boolean
  protectionDisplay?: string
  /** Backup only: where the published package actually lives. */
  target?: 'local' | 'webdav' | 'nextcloud'
  /**
   * Non-fatal notices from the host (e.g. an opted-in AI key that could not be
   * re-sealed onto this machine and must be re-entered).  Never contains key
   * material or a path.
   */
  warnings?: string[]
}

export type MaintenanceQuery =
  | { state: 'found'; status: MaintenanceStatus }
  | { state: 'unknown' }
  | { state: 'unavailable' }

export type CancelAck = {
  accepted: boolean
  state: 'cancelled' | 'too_late' | 'completed' | 'unknown'
}

export interface BackupRestoreHost {
  getStartupMaintenanceState(): Promise<{
    state: 'ready' | 'recovery_required'
    detail?: string
  }>
  chooseBackupTarget(): Promise<
    { ok: true; target: BackupTargetSelection } | { ok: false; canceled: true }
  >
  chooseRestoreSource(): Promise<
    { ok: true; selection: RestoreSelection } | { ok: false; canceled: true }
  >
  startBackup(input: BackupStartInput): Promise<MaintenanceOperationRef>
  startRestoreVerify(input: RestoreVerifyInput): Promise<MaintenanceOperationRef>
  confirmRestore(input: RestoreConfirmInput): Promise<MaintenanceOperationRef>
  queryMaintenance(input: MaintenanceLookupRef): Promise<MaintenanceQuery>
  cancelMaintenance(input: MaintenanceLookupRef): Promise<CancelAck>
}

export const REOPEN_FAILED_MESSAGE = '资料已恢复，重新打开失败，请重启应用'

const TERMINAL_PHASES: ReadonlySet<MaintenancePhase> = new Set([
  'completed',
  'cancelled',
  'error',
  'downloaded',
])

const ACTIVE_PHASES: ReadonlySet<MaintenancePhase> = new Set([
  'selecting',
  'password',
  'creating',
  'verifying',
  'downloading',
  'preview',
  'waiting',
  'protection',
  'switching',
  'reopening',
])

export function isTerminalPhase(phase: MaintenancePhase): boolean {
  return TERMINAL_PHASES.has(phase)
}

export function isActivePhase(phase: MaintenancePhase): boolean {
  return ACTIVE_PHASES.has(phase)
}

/** Cancel is offered until a terminal state; switching/reopening answer honestly. */
export function canCancelPhase(phase: MaintenancePhase): boolean {
  return isActivePhase(phase)
}

export function canClosePhase(phase: MaintenancePhase): boolean {
  return phase === 'idle' || isTerminalPhase(phase)
}

const PHASE_RANK: Record<MaintenancePhase, number> = {
  idle: 0,
  selecting: 1,
  password: 2,
  creating: 3,
  verifying: 4,
  downloading: 4,
  downloaded: 5,
  preview: 5,
  waiting: 6,
  protection: 7,
  switching: 8,
  reopening: 9,
  completed: 10,
  cancelled: 10,
  error: 10,
  recovery_required: 10,
}

/** Same-operation phases are irreversible; a late lower phase is stale. */
export function isPhaseRegression(
  current: MaintenancePhase,
  next: MaintenancePhase,
): boolean {
  return PHASE_RANK[next] < PHASE_RANK[current]
}

export function progressPercent(progress?: MaintenanceProgress): number | null {
  if (
    !progress ||
    progress.indeterminate ||
    typeof progress.done !== 'number' ||
    typeof progress.total !== 'number' ||
    !Number.isFinite(progress.done) ||
    !Number.isFinite(progress.total) ||
    progress.done < 0 ||
    progress.total <= 0
  ) {
    return null
  }
  return Math.max(0, Math.min(100, Math.round((progress.done / progress.total) * 100)))
}

export function progressLabel(progress?: MaintenanceProgress): string {
  if (!progress) return '等待维护操作…'
  const base = progress.stage || '等待维护操作…'
  return progress.message ? `${base}：${progress.message}` : base
}

export function errorText(error?: MaintenanceErrorView): string {
  if (!error) return ''
  if (error.code === 'REOPEN_FAILED') return REOPEN_FAILED_MESSAGE
  if (error.code === 'WRONG_PASSWORD') {
    return error.message || '密码不正确，请重新输入'
  }
  return error.message || '维护操作失败，请按提示处理'
}

/** A state reply is only accepted when it matches this exact operation/request. */
export function statusMatchesRef(
  ref: MaintenanceLookupRef,
  status: MaintenanceStatus,
): boolean {
  if (status.stale) return false
  if ('operationId' in ref) {
    return (
      status.operationId === ref.operationId &&
      status.generation === ref.generation
    )
  }
  return status.requestId === ref.requestId
}

export function operationRefOf(
  status: MaintenanceStatus,
): MaintenanceOperationRef | null {
  if (!status.operationId || status.stale) return null
  return {
    requestId: status.requestId,
    operationId: status.operationId,
    generation: status.generation,
  }
}

export function newRequestId(): string {
  return crypto.randomUUID()
}

export function phaseText(phase: MaintenancePhase, kind: MaintenanceKind): string {
  switch (phase) {
    case 'idle':
      return kind === 'restore' ? '从本地备份恢复' : '备份与恢复'
    case 'selecting':
      return '等待本地文件选择…'
    case 'password':
      return '输入备份密码'
    case 'creating':
      return '正在创建完整备份…'
    case 'verifying':
      return '正在校验备份…'
    case 'downloading':
      return '正在下载远端备份…'
    case 'downloaded':
      return '远端备份已下载'
    case 'preview':
      return '校验完成：确认预览'
    case 'waiting':
      return '正在保存当前工作并等待已接受操作完成…'
    case 'protection':
      return '正在保留恢复前完整保护副本…'
    case 'switching':
      return '正在替换当前档案…'
    case 'reopening':
      return '正在重新打开资料…'
    case 'completed':
      return kind === 'restore' ? '恢复完成' : '备份完成'
    case 'cancelled':
      return '已取消，当前档案未更改'
    case 'error':
      return '维护操作未完成'
    case 'recovery_required':
      return '需要处理上次恢复状态'
  }
}

// ---------------------------------------------------------------------------
// WebDAV (remote backup / cross-machine restore)
// ---------------------------------------------------------------------------

export interface WebdavConfigView {
  configured: boolean
  url?: string
  username?: string
  passwordAvailable: boolean
  detail?: string
}

export interface WebdavVersionView {
  name: string
  size: number
  modifiedAt?: string
}

export interface WebdavConfigSaveInput {
  url: string
  username: string
  password: string
}

export interface WebdavBackupStartInput extends MaintenanceRequestRef {
  /**
   * 2026-11-26 decision: the remote package is either password-encrypted
   * (password set) or an explicitly acknowledged plaintext package.  The
   * host refuses a plaintext upload without the acknowledgement.
   */
  password: string | null
  explicitPlaintext: boolean
  /** Opt-in AI config + provider key inside the encrypted package. */
  includeAiConfig?: boolean
}

export interface WebdavDownloadInput extends MaintenanceRequestRef {
  versionName: string
  /** Listing identity; a changed endpoint invalidates this selection. */
  endpointFingerprint: string
}

export interface WebdavHostMethods {
  getWebdavConfig(): Promise<{
    available: boolean
    config: WebdavConfigView
  }>
  saveWebdavConfig(
    input: WebdavConfigSaveInput,
  ): Promise<{ ok: boolean; config: WebdavConfigView }>
  listWebdavVersions(): Promise<{
    versions: WebdavVersionView[]
    endpointFingerprint: string
  }>
  startWebdavBackup(
    input: WebdavBackupStartInput,
  ): Promise<MaintenanceOperationRef>
  startWebdavDownload(
    input: WebdavDownloadInput,
  ): Promise<MaintenanceOperationRef>
  releaseWebdavSelection(selectionId: string): Promise<{ released: boolean }>
}

export class WebdavHostError extends Error {
  code: string

  constructor(code: string, message: string) {
    super(message)
    this.code = code
  }
}

function webdavRawConfig(raw: unknown): WebdavConfigView {
  const value = (raw ?? {}) as Record<string, unknown>
  const config: WebdavConfigView = {
    configured: value.configured === true,
    passwordAvailable: value.password_available === true,
  }
  if (typeof value.url === 'string' && value.url) config.url = value.url
  if (typeof value.username === 'string' && value.username) {
    config.username = value.username
  }
  if (typeof value.detail === 'string' && value.detail) config.detail = value.detail
  return config
}

function webdavRawError(raw: Record<string, unknown>): never {
  const error = (raw.error ?? {}) as Record<string, unknown>
  throw new WebdavHostError(
    String(error.code ?? 'WEBDAV_HOST_ERROR'),
    String(error.message ?? 'WebDAV 操作失败，请稍后重试'),
  )
}

function webdavBridgeApi(): Record<string, unknown> | null {
  // P2a: the browser runtime has no host bridge; never probe window.pywebview.
  if (isWebRuntime()) return null
  const candidate = (globalThis as { window?: { pywebview?: { api?: unknown } } })
    .window?.pywebview?.api
  return candidate && typeof candidate === 'object'
    ? (candidate as Record<string, unknown>)
    : null
}

function webdavOperationRef(raw: unknown): MaintenanceOperationRef {
  const value = (raw ?? {}) as Record<string, unknown>
  if (value.error) webdavRawError(value)
  const requestId = String(value.request_id ?? '')
  const operationId = String(value.operation_id ?? '')
  if (!requestId || !operationId) throw new WebdavHostError('WEBDAV_HOST_ERROR', '维护服务未返回操作编号')
  return {
    requestId,
    operationId,
    generation: Number(value.generation ?? 0),
  }
}

/**
 * Default pywebview adapter for the WebDAV endpoints.  The panel receives the
 * regular ``BackupRestoreHost`` from the bridge; when that object does not
 * implement the WebDAV methods this adapter calls the allowlisted host API
 * directly.  Credentials stay in this process; no URL with userinfo and no
 * password is ever placed in a DTO.
 */
export function createWebdavHost(): WebdavHostMethods {
  return {
    async getWebdavConfig() {
      const api = webdavBridgeApi()
      if (!api || typeof api.webdav_get_config !== 'function') {
        return { available: false, config: { configured: false, passwordAvailable: false } }
      }
      const raw = (await (api.webdav_get_config as () => Promise<Record<string, unknown>>)()) ?? {}
      return {
        available: raw.available === true,
        config: webdavRawConfig(raw.config),
      }
    },
    async saveWebdavConfig(input) {
      const api = webdavBridgeApi()
      if (!api || typeof api.save_webdav_config !== 'function') {
        throw new WebdavHostError('WEBDAV_UNAVAILABLE', '本机未启用 WebDAV 备份')
      }
      const raw =
        (await (
          api.save_webdav_config as (payload: unknown) => Promise<Record<string, unknown>>
        )({
          url: input.url,
          username: input.username,
          password: input.password,
        })) ?? {}
      if (raw.error) webdavRawError(raw)
      return { ok: raw.ok === true, config: webdavRawConfig(raw.config) }
    },
    async listWebdavVersions() {
      const api = webdavBridgeApi()
      if (!api || typeof api.webdav_list_versions !== 'function') {
        throw new WebdavHostError('WEBDAV_UNAVAILABLE', '本机未启用 WebDAV 备份')
      }
      const raw =
        (await (api.webdav_list_versions as () => Promise<Record<string, unknown>>)()) ?? {}
      if (raw.error) webdavRawError(raw)
      const versions = Array.isArray(raw.versions) ? raw.versions : []
      return {
        versions: versions.map((item) => {
          const value = (item ?? {}) as Record<string, unknown>
          return {
            name: String(value.name ?? ''),
            size: Number(value.size ?? 0),
            modifiedAt:
              typeof value.modified_at === 'string' ? value.modified_at : undefined,
          }
        }),
        endpointFingerprint: String(raw.endpoint_fingerprint ?? ''),
      }
    },
    async startWebdavBackup(input) {
      const api = webdavBridgeApi()
      if (!api || typeof api.start_webdav_backup !== 'function') {
        throw new WebdavHostError('WEBDAV_UNAVAILABLE', '本机未启用 WebDAV 备份')
      }
      return webdavOperationRef(
        await (
          api.start_webdav_backup as (payload: unknown) => Promise<unknown>
        )({
          request_id: input.requestId,
          password: input.password,
          explicit_plaintext: input.explicitPlaintext === true,
          ...(input.includeAiConfig === true ? { include_ai_config: true } : {}),
        }),
      )
    },
    async startWebdavDownload(input) {
      const api = webdavBridgeApi()
      if (!api || typeof api.start_webdav_download !== 'function') {
        throw new WebdavHostError('WEBDAV_UNAVAILABLE', '本机未启用 WebDAV 备份')
      }
      return webdavOperationRef(
        await (
          api.start_webdav_download as (payload: unknown) => Promise<unknown>
        )({
          request_id: input.requestId,
          version_name: input.versionName,
          endpoint_fingerprint: input.endpointFingerprint,
        }),
      )
    },
    async releaseWebdavSelection(selectionId) {
      const api = webdavBridgeApi()
      if (!api || typeof api.release_webdav_selection !== 'function') {
        return { released: false }
      }
      try {
        const raw =
          (await (
            api.release_webdav_selection as (payload: unknown) => Promise<Record<string, unknown>>
          )({ selection_id: selectionId })) ?? {}
        return { released: raw.released === true }
      } catch {
        return { released: false }
      }
    },
  }
}

/** Resolve the panel's WebDAV methods: host object first, bridge fallback. */
export function resolveWebdavHost(host: BackupRestoreHost): WebdavHostMethods {
  const candidate = host as unknown as Partial<WebdavHostMethods>
  if (
    typeof candidate.getWebdavConfig === 'function' &&
    typeof candidate.saveWebdavConfig === 'function' &&
    typeof candidate.listWebdavVersions === 'function' &&
    typeof candidate.startWebdavBackup === 'function' &&
    typeof candidate.startWebdavDownload === 'function' &&
    typeof candidate.releaseWebdavSelection === 'function'
  ) {
    return candidate as WebdavHostMethods
  }
  return createWebdavHost()
}

/**
 * Independent Nextcloud backup target.  It is the same WebDAV protocol and the
 * same protections, with its own endpoint and credentials, so the panel can
 * offer it beside the generic WebDAV target.  The adapter only forwards
 * display-safe fields; credentials stay in the host process.
 */
export interface NextcloudHostMethods {
  getNextcloudConfig(): Promise<{
    available: boolean
    config: WebdavConfigView
  }>
  saveNextcloudConfig(
    input: WebdavConfigSaveInput,
  ): Promise<{ ok: boolean; config: WebdavConfigView }>
  listNextcloudVersions(): Promise<{
    versions: WebdavVersionView[]
    endpointFingerprint: string
  }>
  startNextcloudBackup(
    input: WebdavBackupStartInput,
  ): Promise<MaintenanceOperationRef>
  startNextcloudDownload(
    input: WebdavDownloadInput,
  ): Promise<MaintenanceOperationRef>
}

export function createNextcloudHost(): NextcloudHostMethods {
  return {
    async getNextcloudConfig() {
      const api = webdavBridgeApi()
      if (!api || typeof api.nextcloud_get_config !== 'function') {
        return {
          available: false,
          config: { configured: false, passwordAvailable: false },
        }
      }
      const raw =
        (await (
          api.nextcloud_get_config as () => Promise<Record<string, unknown>>
        )()) ?? {}
      return {
        available: raw.available === true,
        config: webdavRawConfig(raw.config),
      }
    },
    async saveNextcloudConfig(input) {
      const api = webdavBridgeApi()
      if (!api || typeof api.save_nextcloud_config !== 'function') {
        throw new WebdavHostError(
          'NEXTCLOUD_UNAVAILABLE',
          '本机未启用 Nextcloud 备份',
        )
      }
      const raw =
        (await (
          api.save_nextcloud_config as (
            payload: unknown,
          ) => Promise<Record<string, unknown>>
        )({
          url: input.url,
          username: input.username,
          password: input.password,
        })) ?? {}
      if (raw.error) webdavRawError(raw)
      return { ok: raw.ok === true, config: webdavRawConfig(raw.config) }
    },
    async listNextcloudVersions() {
      const api = webdavBridgeApi()
      if (!api || typeof api.nextcloud_list_versions !== 'function') {
        throw new WebdavHostError(
          'NEXTCLOUD_UNAVAILABLE',
          '本机未启用 Nextcloud 备份',
        )
      }
      const raw =
        (await (
          api.nextcloud_list_versions as () => Promise<Record<string, unknown>>
        )()) ?? {}
      if (raw.error) webdavRawError(raw)
      const versions = Array.isArray(raw.versions) ? raw.versions : []
      return {
        versions: versions.map((item) => {
          const value = (item ?? {}) as Record<string, unknown>
          return {
            name: String(value.name ?? ''),
            size: Number(value.size ?? 0),
            modifiedAt:
              typeof value.modified_at === 'string'
                ? value.modified_at
                : undefined,
          }
        }),
        endpointFingerprint: String(raw.endpoint_fingerprint ?? ''),
      }
    },
    async startNextcloudBackup(input) {
      const api = webdavBridgeApi()
      if (!api || typeof api.start_nextcloud_backup !== 'function') {
        throw new WebdavHostError(
          'NEXTCLOUD_UNAVAILABLE',
          '本机未启用 Nextcloud 备份',
        )
      }
      return webdavOperationRef(
        await (
          api.start_nextcloud_backup as (
            payload: unknown,
          ) => Promise<unknown>
        )({
          request_id: input.requestId,
          password: input.password,
          explicit_plaintext: input.explicitPlaintext === true,
          ...(input.includeAiConfig === true ? { include_ai_config: true } : {}),
        }),
      )
    },
    async startNextcloudDownload(input) {
      const api = webdavBridgeApi()
      if (!api || typeof api.start_nextcloud_download !== 'function') {
        throw new WebdavHostError(
          'NEXTCLOUD_UNAVAILABLE',
          '本机未启用 Nextcloud 备份',
        )
      }
      return webdavOperationRef(
        await (
          api.start_nextcloud_download as (
            payload: unknown,
          ) => Promise<unknown>
        )({
          request_id: input.requestId,
          version_name: input.versionName,
          endpoint_fingerprint: input.endpointFingerprint,
        }),
      )
    },
  }
}

/** Resolve the Nextcloud methods: host object first, bridge fallback. */
export function resolveNextcloudHost(
  host: BackupRestoreHost,
): NextcloudHostMethods | null {
  const candidate = host as unknown as Partial<NextcloudHostMethods>
  if (
    typeof candidate.getNextcloudConfig === 'function' &&
    typeof candidate.saveNextcloudConfig === 'function' &&
    typeof candidate.listNextcloudVersions === 'function' &&
    typeof candidate.startNextcloudBackup === 'function' &&
    typeof candidate.startNextcloudDownload === 'function'
  ) {
    return candidate as NextcloudHostMethods
  }
  const api = webdavBridgeApi()
  if (
    api &&
    typeof api.nextcloud_get_config === 'function' &&
    typeof api.save_nextcloud_config === 'function' &&
    typeof api.nextcloud_list_versions === 'function' &&
    typeof api.start_nextcloud_backup === 'function' &&
    typeof api.start_nextcloud_download === 'function'
  ) {
    return createNextcloudHost()
  }
  return null
}

function scheduleView(raw: unknown): BackupScheduleView {
  const value = (raw ?? {}) as Record<string, unknown>
  const destination: 'local' | 'webdav' | 'nextcloud' =
    value.destination === 'webdav'
      ? 'webdav'
      : value.destination === 'nextcloud'
        ? 'nextcloud'
        : 'local'
  const localTime =
    typeof value.local_time === 'string' && /^\d{2}:\d{2}$/.test(value.local_time)
      ? value.local_time
      : '02:00'
  // Hours are authoritative; a host that only reported days is treated as
  // days × 24 so an older build still yields a sensible interval.
  const hours =
    Number.isInteger(value.interval_hours) && Number(value.interval_hours) >= 1
      ? Number(value.interval_hours)
      : Number.isInteger(value.interval_days) && Number(value.interval_days) >= 1
        ? Number(value.interval_days) * 24
        : 24
  return {
    enabled: value.enabled === true,
    destination,
    local_time: localTime,
    interval_hours: hours,
    interval_days: Math.max(1, Math.floor(hours / 24)),
    folder_display:
      typeof value.folder_display === 'string' ? value.folder_display : undefined,
    encrypted: value.encrypted === true,
    include_ai_config:
      value.encrypted === true && value.include_ai_config === true,
    last_success:
      typeof value.last_success === 'string' ? value.last_success : null,
    last_error: typeof value.last_error === 'string' ? value.last_error : null,
  }
}

function scheduleResult(raw: unknown): BackupScheduleView {
  const value = (raw ?? {}) as Record<string, unknown>
  if (value.error) {
    const error = (value.error ?? {}) as Record<string, unknown>
    throw new WebdavHostError(
      String(error.code ?? 'BACKUP_SCHEDULE_ERROR'),
      String(error.message ?? '备份计划操作失败，请稍后重试'),
    )
  }
  return scheduleView(value.schedule)
}

/**
 * Default pywebview adapter for the automatic-backup schedule.  The host owns
 * the folder id, password/DPAPI storage and native timer; this adapter only
 * passes display-safe fields.
 */
export function createBackupScheduleHost(): BackupScheduleHost {
  return {
    async getBackupSchedule() {
      const api = webdavBridgeApi()
      if (!api || typeof api.get_backup_schedule !== 'function') {
        throw new WebdavHostError('BACKUP_SCHEDULE_UNAVAILABLE', '本机未启用自动备份计划')
      }
      const raw = (await (api.get_backup_schedule as () => Promise<unknown>)()) ?? {}
      return scheduleResult(raw)
    },
    async setBackupSchedule(input) {
      const api = webdavBridgeApi()
      if (!api || typeof api.set_backup_schedule !== 'function') {
        throw new WebdavHostError('BACKUP_SCHEDULE_UNAVAILABLE', '本机未启用自动备份计划')
      }
      const raw =
        (await (
          api.set_backup_schedule as (payload: unknown) => Promise<unknown>
        )({
          enabled: input.enabled,
          destination: input.destination,
          local_time: input.local_time,
          interval_hours: input.interval_hours,
          // Legacy mirror so an older host that only knows days still works.
          interval_days: Math.max(1, Math.floor(input.interval_hours / 24) || 1),
          ...(input.folder_id ? { folder_id: input.folder_id } : {}),
          ...(input.password ? { password: input.password } : {}),
          // The host stores encryption as an explicit mode; deriving it from
          // the acknowledgement keeps password/plaintext switching real
          // instead of silently retaining the previous mode.
          encrypted: input.explicit_plaintext !== true,
          explicit_plaintext: input.explicit_plaintext === true,
          include_ai_config:
            input.explicit_plaintext !== true &&
            input.include_ai_config === true,
        })) ?? {}
      return scheduleResult(raw)
    },
    async chooseBackupScheduleFolder() {
      const api = webdavBridgeApi()
      if (!api || typeof api.choose_backup_schedule_folder !== 'function') {
        throw new WebdavHostError('BACKUP_SCHEDULE_UNAVAILABLE', '本机未启用自动备份目录选择')
      }
      const raw =
        (await (
          api.choose_backup_schedule_folder as () => Promise<Record<string, unknown>>
        )()) ?? {}
      if (raw.error) {
        const error = (raw.error ?? {}) as Record<string, unknown>
        throw new WebdavHostError(
          String(error.code ?? 'BACKUP_SCHEDULE_ERROR'),
          String(error.message ?? '无法选择自动备份目录'),
        )
      }
      return {
        folderId: String(raw.folder_id ?? ''),
        displayName: String(raw.display_name ?? ''),
      }
    },
  }
}

export function resolveBackupScheduleHost(
  host: BackupRestoreHost,
): BackupScheduleHost | null {
  const candidate = host as unknown as Partial<BackupScheduleHost>
  if (
    typeof candidate.getBackupSchedule === 'function' &&
    typeof candidate.setBackupSchedule === 'function' &&
    typeof candidate.chooseBackupScheduleFolder === 'function'
  ) {
    return candidate as BackupScheduleHost
  }
  const api = webdavBridgeApi()
  if (
    api &&
    typeof api.get_backup_schedule === 'function' &&
    typeof api.set_backup_schedule === 'function' &&
    typeof api.choose_backup_schedule_folder === 'function'
  ) {
    return createBackupScheduleHost()
  }
  return null
}
