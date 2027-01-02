/**
 * B2 backup/restore UI contract and pure state helpers.
 *
 * This module is intentionally UI-facing: the real native file chooser, file
 * handles, page ticket, session and core/runtime maintenance engine live in
 * the host adapter owned by the integrating session.  The panel never sees a
 * path, PID, command or URL; it only receives opaque request/operation ids and
 * display-safe DTOs.
 */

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
    plans?: number | null
    observations?: number | null
    photos?: number | null
    listeningRecords?: number | null
    listeningPhotos?: number | null
    others?: number | null
  }
  profilePresent?: boolean
  sourceRevision?: string
  targetRevision?: string
  credentialConfigured?: boolean
  credentialReady?: boolean
  warnings?: string[]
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
  /** Fixed non-fatal host warning keys; rendered only through a whitelist. */
  warnings?: string[]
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
  /** Read-only continuity status; old hosts may omit this method. */
  getBackupContinuityStatus?(): Promise<unknown>
  /** WD4 restricted workbench status/actions (old hosts may omit). */
  getBackupWorkbenchStatus?(): Promise<unknown>
  setBackupWorkbenchUnsavedInput?(input: {
    seq: number
    unsavedInput: boolean
    pageTicket: string
  }): Promise<unknown>
  startBackupWorkbenchCheck?(): Promise<unknown>
  confirmBackupWorkbenchTargetConsent?(input: {
    confirmed: true
    binding: string
  }): Promise<unknown>
  confirmBackupWorkbenchEmptyTargetRoot?(input: {
    confirmed: true
    binding: string
  }): Promise<unknown>
  /** WD5 restricted continuation actions (old hosts may omit). */
  verifyBackupWorkbenchRemote?(input: {
    binding: string
    password?: string | null
  }): Promise<unknown>
  startBackupWorkbenchContinuation?(input: {
    binding: string
  }): Promise<unknown>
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

export const RESTORE_RECOVERED_PENDING_TITLE = '资料已恢复，接续状态待核对'
export const REOPEN_FAILED_DESCRIPTION =
  '资料已写入恢复内容，但重新打开失败；请重启应用核对当前档案。不会自动重装，也不会自动上传。'
export const RESTORE_PENDING_DESCRIPTION =
  '资料已恢复并重新打开，但接续状态待核对：接续基准或账本尚未确认；请重启应用后核对当前档案与备份状态，不会自动重装，也不会自动上传。'

export function isRestorePendingCode(code: string | undefined): boolean {
  return code === 'CONTINUITY_COMMIT_PENDING' || code === 'CONTINUITY_COMMIT_STALE'
}

export function errorText(error?: MaintenanceErrorView): string {
  if (!error) return ''
  if (error.code === 'REOPEN_FAILED') return REOPEN_FAILED_MESSAGE
  if (isRestorePendingCode(error.code)) return RESTORE_RECOVERED_PENDING_TITLE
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

/** Fixed teacher-facing messages; raw host text is never rendered. */
export const WEBDAV_ERROR_MESSAGES: Readonly<Record<string, string>> = {
  WEBDAV_AUTH_FAILED: 'WebDAV 用户名或密码不正确，或没有访问权限',
  WEBDAV_UNAVAILABLE: '本机未启用 WebDAV 备份',
  WEBDAV_NOT_CONFIGURED: '尚未配置 WebDAV',
  WEBDAV_CONNECT_FAILED: '无法连接 WebDAV，请检查地址和网络后重试',
  WEBDAV_COLLECTION_FAILED: '未找到 WebDAV 目录，请检查地址或访问权限',
  WEBDAV_TIMEOUT: '连接 WebDAV 超时，请稍后重试',
  WEBDAV_RESPONSE_INVALID: 'WebDAV 返回内容不完整，请稍后重试',
  WEBDAV_VERSION_COLLISION: '远端版本冲突，请重新核对',
  WEBDAV_BUSY: '已有 WebDAV 操作正在进行，请稍后重试',
  NEXTCLOUD_UNAVAILABLE: '本机未启用 Nextcloud 备份',
  NEXTCLOUD_BUSY: '已有 Nextcloud 操作正在进行，请稍后重试',
  BACKUP_SCHEDULE_UNAVAILABLE: '本机未启用自动备份计划',
  BACKUP_SCHEDULE_ERROR: '自动备份计划操作失败，请稍后重试',
  WEBDAV_HOST_ERROR: 'WebDAV 操作未得到有效结果，请稍后重试',
}

export function webdavErrorText(err: unknown): string {
  const code =
    err &&
    typeof err === 'object' &&
    typeof (err as { code?: unknown }).code === 'string'
      ? (err as { code: string }).code
      : ''
  return (
    WEBDAV_ERROR_MESSAGES[code] ??
    'WebDAV 操作失败，请检查地址、用户名或密码后重试'
  )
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
  const code = String(error.code ?? 'WEBDAV_HOST_ERROR')
  throw new WebdavHostError(
    code,
    WEBDAV_ERROR_MESSAGES[code] ?? 'WebDAV 操作失败，请稍后重试',
  )
}

function webdavBridgeApi(): Record<string, unknown> | null {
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

// ---------------------------------------------------------------------------
// Read-only backup continuity status (WD1)
// ---------------------------------------------------------------------------

export const BACKUP_UNSAVED_INPUT_NOTICE =
  '未保存输入不会进入备份；离开时仍按原有未保存保护提示。'

export type BackupContinuityState =
  | 'covered'
  | 'unuploaded'
  | 'uncovered'
  | 'unknown'
  | 'unconfigured'
  | 'restore_pending'
  | 'config_pending'
  | 'ledger_corrupt'
  | 'ledger_unavailable'
  | 'unavailable'

const BACKUP_CONTINUITY_STATES: ReadonlySet<string> = new Set<BackupContinuityState>([
  'covered',
  'unuploaded',
  'uncovered',
  'unknown',
  'unconfigured',
  'restore_pending',
  'config_pending',
  'ledger_corrupt',
  'ledger_unavailable',
  'unavailable',
])

export interface BackupContinuityFailure {
  /** Localized display time; null when the host time was missing/invalid. */
  at: string | null
  /** Fixed short teacher-facing text; never a raw host code or error payload. */
  message: string
}

/** Display-safe view of the 05 read bridge DTO (no IDs, accounts, paths or raw errors). */
export interface BackupContinuityView {
  available: boolean
  state: BackupContinuityState
  localChangeSeq: number | null
  /** Current target confirmed position only when target/archive evidence is current. */
  coveredChangeSeq: number | null
  /** True only for current-target verified baselines (never for corrupt/pending/unconfigured). */
  targetProofCurrent: boolean
  hasUnuploadedChanges: boolean | null
  /** Current-target timestamps only; historical/other-target times are kept separately. */
  confirmedUploadAt: string | null
  adoptedAt: string | null
  /** Clearly historical records when target/current proof cannot be attributed. */
  historicalConfirmedUploadAt: string | null
  historicalAdoptedAt: string | null
  uploadUnknown: boolean
  uploading: boolean
  restorePending: boolean
  configPending: boolean
  lastLocalBackupAt: string | null
  lastPlanSuccessAt: string | null
  lastFailure: BackupContinuityFailure | null
  /** Fixed short reason hints (never raw codes or host strings). */
  notices: string[]
}

export interface BackupContinuityHost {
  getBackupContinuityStatus(): Promise<unknown>
}

export interface BackupContinuityPresentation {
  tone: 'success' | 'warning' | 'info' | 'error'
  headline: string
  detail: string
  facts: string[]
  unsavedNotice: string
}

const BACKUP_REASON_MESSAGES: Readonly<Record<string, string>> = {
  CONTINUITY_STORE_UNAVAILABLE: '本机接续记录不可用。',
  CONTINUITY_LEDGER_UNAVAILABLE: '本机覆盖记录不可读。',
  CONTINUITY_LEDGER_CORRUPT: '本机覆盖记录损坏。',
  CONTINUITY_LEDGER_MISSING: '当前目标尚无确认记录。',
  CONTINUITY_ARCHIVE_UNVERIFIED: '当前档案或资源尚未核对完整。',
  CONTINUITY_ARCHIVE_CHANGED: '当前档案与覆盖记录不一致。',
  CONTINUITY_TARGET_UNCONFIGURED: '尚未配置 WebDAV 目标。',
  CONTINUITY_TARGET_UNVERIFIED: '当前 WebDAV 目标尚未核对。',
  CONTINUITY_RESTORE_PENDING: '恢复尚未确认完成。',
  CONTINUITY_CONFIG_PENDING: '目标配置保存尚未确认。',
  UPLOAD_RESULT_UNKNOWN: '上次上传结果待核对。',
  CONTINUITY_ADOPTION_UNVERIFIED: '恢复采用尚未核实。',
  COVERAGE_CURRENT_N_UNKNOWN: '本机保存位置尚未确认。',
  COVERAGE_AHEAD_OF_LOCAL: '目标确认位置超出现有本机保存位置。',
  CONTINUITY_STATUS_UNAVAILABLE: '暂时无法读取本机状态。',
  CONTINUITY_BRIDGE_UNAVAILABLE: '本机尚未提供备份状态。',
  HOST_CORE_UNAVAILABLE: '本机维护服务尚未就绪。',
  HOST_RETIRED: '本机维护服务已退休。',
}
const BACKUP_DEFAULT_REASON_MESSAGE = '状态待核对。'

const BACKUP_FAILURE_MESSAGES: Readonly<Record<string, string>> = {
  CONTINUITY_PROOF_MISMATCH: '上传内容核对不一致',
  CONTINUITY_ADOPTION_UNVERIFIED: '恢复采用尚未核实',
  CONTINUITY_SCOPE_CHANGED: '目标已变化，本次未计入',
  CONTINUITY_RESULT_STALE: '结果已过期，未计入',
  CONTINUITY_LEDGER_WRITE_FAILED: '覆盖记录未保存',
  BACKUP_UPLOAD_UNKNOWN: '上传结果待核对',
  BACKUP_UPLOAD_UNVERIFIED: '上传结果待核对',
  BACKUP_UPLOAD_SIZE_ONLY: '仅确认文件大小，结果待核对',
  WEBDAV_VERSION_COLLISION: '远端版本冲突，结果待核对',
  HOST_RETIRED: '维护服务已退休，本次未计入',
}

const BACKUP_CONTINUITY_TIMESTAMP =
  /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,9}))?)?(Z|[+-]\d{2}:\d{2})$/

function backupContinuityDisplayTime(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const text = value.trim()
  if (!text || text.length > 40) return null
  const match = BACKUP_CONTINUITY_TIMESTAMP.exec(text)
  if (!match) return null
  const year = Number(match[1])
  const month = Number(match[2])
  const day = Number(match[3])
  const hour = Number(match[4])
  const minute = Number(match[5])
  const second = Number(match[6] ?? '0')
  if (
    month < 1 ||
    month > 12 ||
    day < 1 ||
    day > 31 ||
    hour > 23 ||
    minute > 59 ||
    second > 59
  ) {
    return null
  }
  const zone = match[8]
  if (zone && zone !== 'Z') {
    const offsetHour = Number(zone.slice(1, 3))
    const offsetMinute = Number(zone.slice(4, 6))
    if (offsetHour > 23 || offsetMinute > 59) return null
  }
  const probe = new Date(Date.UTC(year, month - 1, day, hour, minute, second))
  if (
    probe.getUTCFullYear() !== year ||
    probe.getUTCMonth() !== month - 1 ||
    probe.getUTCDate() !== day ||
    probe.getUTCHours() !== hour ||
    probe.getUTCMinutes() !== minute ||
    probe.getUTCSeconds() !== second
  ) {
    return null
  }
  const instant = parseBackupInstant(text)
  if (!instant || Number.isNaN(instant.getTime())) return null
  return BACKUP_DATE_FORMATTER.format(instant)
}

function continuitySeq(value: unknown): number | null {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
    ? value
    : null
}

function continuityBool(value: unknown): boolean | null {
  return typeof value === 'boolean' ? value : null
}

function backupFailureMessage(code: string): string {
  const key = code.slice(0, 80)
  const known = BACKUP_FAILURE_MESSAGES[key]
  if (known) return known
  if (key.startsWith('CONTINUITY_')) return '接续操作未确认成功'
  if (
    key.startsWith('WEBDAV_') ||
    key.startsWith('NEXTCLOUD_') ||
    key.startsWith('BACKUP_')
  ) {
    return '远端备份未确认成功'
  }
  return '操作未确认成功'
}

function backupContinuityFailure(value: unknown): BackupContinuityFailure | null {
  if (value === null || value === undefined) return null
  let at: string | null = null
  let code = ''
  if (value && typeof value === 'object' && !Array.isArray(value)) {
    const record = value as Record<string, unknown>
    at = backupContinuityDisplayTime(record.at)
    code = typeof record.code === 'string' ? record.code : ''
  }
  return { at, message: backupFailureMessage(code) }
}

function backupContinuityNotices(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  const result: string[] = []
  for (const item of value.slice(0, 16)) {
    if (typeof item !== 'string') continue
    const code = item.slice(0, 80)
    const message =
      BACKUP_REASON_MESSAGES[code] ?? BACKUP_DEFAULT_REASON_MESSAGE
    if (!result.includes(message)) result.push(message)
    if (result.length >= 4) break
  }
  return result
}

/**
 * Normalize the 05 safe read bridge DTO conservatively. Unknown/malformed fields
 * never become a positive coverage claim; target-specific times/positions are
 * only attributed to the current target when the evidence is actually current.
 */
export function normalizeBackupContinuityStatus(
  raw: unknown,
): BackupContinuityView {
  const isRecord = raw !== null && typeof raw === 'object' && !Array.isArray(raw)
  const value = isRecord ? (raw as Record<string, unknown>) : {}
  const available = isRecord && value.available === true
  const rawStateText =
    isRecord && typeof value.state === 'string' ? value.state.slice(0, 80) : ''
  const rawStateValid = BACKUP_CONTINUITY_STATES.has(rawStateText)
  const rawState: BackupContinuityState = rawStateValid
    ? (rawStateText as BackupContinuityState)
    : 'unknown'
  const rawReasons =
    isRecord && Array.isArray(value.reasons) ? value.reasons : null
  const reasonCodes: string[] = []
  if (rawReasons) {
    for (const item of rawReasons.slice(0, 16)) {
      if (typeof item === 'string') reasonCodes.push(item.slice(0, 80))
    }
  }
  const notices = backupContinuityNotices(rawReasons)
  const addNotice = (message: string) => {
    if (message && !notices.includes(message) && notices.length < 4) {
      notices.push(message)
    }
  }
  const hasReason = (code: string) => reasonCodes.includes(code)

  const hasErrorField =
    isRecord &&
    Object.prototype.hasOwnProperty.call(value, 'error') &&
    value.error !== null &&
    value.error !== undefined
  let errorState: BackupContinuityState | null = null
  if (hasErrorField) {
    let errorCode = ''
    if (
      value.error &&
      typeof value.error === 'object' &&
      !Array.isArray(value.error)
    ) {
      const record = value.error as Record<string, unknown>
      if (typeof record.code === 'string') {
        errorCode = record.code.slice(0, 80)
      }
    }
    if (errorCode === 'CONTINUITY_LEDGER_CORRUPT') errorState = 'ledger_corrupt'
    else if (
      errorCode === 'CONTINUITY_LEDGER_UNAVAILABLE' ||
      errorCode === 'CONTINUITY_STORE_UNAVAILABLE'
    ) {
      errorState = 'ledger_unavailable'
    } else {
      errorState = 'unknown'
    }
  }
  if (hasErrorField && errorState === 'unknown') {
    addNotice('状态异常，待核对。')
  }

  const rawHasUnuploaded = available
    ? continuityBool(value.has_unuploaded_changes)
    : null
  const rawUploadUnknown = available ? continuityBool(value.upload_unknown) : null
  const rawUploading = available ? continuityBool(value.uploading) : null
  const rawRestorePending = available
    ? continuityBool(value.restore_pending)
    : null
  const rawConfigPending = available
    ? continuityBool(value.config_pending)
    : null

  const restorePending =
    isRecord &&
    (rawRestorePending === true ||
      rawState === 'restore_pending' ||
      hasReason('CONTINUITY_RESTORE_PENDING'))
  const configPending =
    isRecord &&
    (rawConfigPending === true ||
      rawState === 'config_pending' ||
      hasReason('CONTINUITY_CONFIG_PENDING'))
  const targetUnconfigured =
    available &&
    (rawState === 'unconfigured' ||
      hasReason('CONTINUITY_TARGET_UNCONFIGURED'))
  const targetUnverified =
    available &&
    (hasReason('CONTINUITY_TARGET_UNVERIFIED') ||
      hasReason('CONTINUITY_ARCHIVE_UNVERIFIED') ||
      hasReason('CONTINUITY_ARCHIVE_CHANGED') ||
      hasReason('CONTINUITY_ADOPTION_UNVERIFIED'))
  const coverageIssue =
    available &&
    (hasReason('COVERAGE_AHEAD_OF_LOCAL') ||
      hasReason('COVERAGE_CURRENT_N_UNKNOWN'))
  const corruptReason = available && hasReason('CONTINUITY_LEDGER_CORRUPT')
  const unavailableReason =
    available &&
    (hasReason('CONTINUITY_LEDGER_UNAVAILABLE') ||
      hasReason('CONTINUITY_STORE_UNAVAILABLE'))

  let state: BackupContinuityState = !isRecord
    ? 'unavailable'
    : available
      ? rawStateValid
        ? rawState
        : 'unknown'
      : 'unavailable'
  if (!isRecord) {
    state = 'unavailable'
  } else if (
    errorState === 'ledger_corrupt' ||
    corruptReason ||
    rawState === 'ledger_corrupt'
  ) {
    state = 'ledger_corrupt'
  } else if (
    errorState === 'ledger_unavailable' ||
    unavailableReason ||
    rawState === 'ledger_unavailable'
  ) {
    state = 'ledger_unavailable'
  } else if (errorState === 'unknown') {
    state = 'unknown'
  } else if (restorePending) {
    state = 'restore_pending'
  } else if (configPending) {
    state = 'config_pending'
  } else if (!available) {
    state = 'unavailable'
  } else if (targetUnconfigured) {
    state = 'unconfigured'
  } else if (targetUnverified || coverageIssue) {
    state = 'unknown'
  } else if (rawStateValid) {
    state = rawState
  } else {
    state = 'unknown'
  }

  const localChangeSeq = available
    ? continuitySeq(value.local_change_seq)
    : null
  const coveredRawSeq = available
    ? continuitySeq(value.covered_change_seq)
    : null
  const hasUnuploadedChanges = available ? rawHasUnuploaded : null
  const uploadUnknown = available ? rawUploadUnknown !== false : true
  const uploading = rawUploading === true
  const confirmedParsed = isRecord
    ? backupContinuityDisplayTime(value.confirmed_upload_at)
    : null
  const adoptedParsed = isRecord
    ? backupContinuityDisplayTime(value.adopted_at)
    : null
  const lastLocalBackupAt = isRecord
    ? backupContinuityDisplayTime(value.last_local_backup_at)
    : null
  const lastPlanSuccessAt = isRecord
    ? backupContinuityDisplayTime(value.last_plan_success_at)
    : null
  const lastFailure = isRecord
    ? backupContinuityFailure(value.last_failure)
    : null
  const hasLastFailureField =
    isRecord && Object.prototype.hasOwnProperty.call(value, 'last_failure')
  const rawReasonsEmpty = rawReasons !== null && rawReasons.length === 0

  const strictCovered =
    available &&
    isRecord &&
    rawStateValid &&
    rawState === 'covered' &&
    state === 'covered' &&
    !hasErrorField &&
    rawReasonsEmpty &&
    hasLastFailureField &&
    lastFailure === null &&
    rawHasUnuploaded === false &&
    rawUploadUnknown === false &&
    rawUploading === false &&
    rawRestorePending === false &&
    rawConfigPending === false &&
    localChangeSeq !== null &&
    coveredRawSeq !== null &&
    localChangeSeq === coveredRawSeq &&
    (confirmedParsed !== null || adoptedParsed !== null) &&
    !restorePending &&
    !configPending &&
    !targetUnverified &&
    !coverageIssue &&
    !targetUnconfigured

  const strictUnuploaded =
    available &&
    rawStateValid &&
    rawState === 'unuploaded' &&
    state === 'unuploaded' &&
    !hasErrorField &&
    rawReasonsEmpty &&
    hasLastFailureField &&
    lastFailure === null &&
    rawHasUnuploaded === true &&
    rawUploadUnknown === false &&
    rawUploading === false &&
    rawRestorePending === false &&
    rawConfigPending === false &&
    localChangeSeq !== null &&
    coveredRawSeq !== null &&
    localChangeSeq > coveredRawSeq &&
    !restorePending &&
    !configPending &&
    !targetUnverified &&
    !coverageIssue &&
    !targetUnconfigured

  const strictUncovered =
    available &&
    rawStateValid &&
    rawState === 'uncovered' &&
    state === 'uncovered' &&
    !hasErrorField &&
    rawReasonsEmpty &&
    hasLastFailureField &&
    lastFailure === null &&
    rawHasUnuploaded !== null &&
    rawUploadUnknown === false &&
    rawUploading === false &&
    rawRestorePending === false &&
    rawConfigPending === false &&
    localChangeSeq !== null &&
    coveredRawSeq === null &&
    confirmedParsed === null &&
    adoptedParsed === null &&
    !restorePending &&
    !configPending &&
    !targetUnverified &&
    !coverageIssue &&
    !targetUnconfigured

  const onlyUploadUnknownReason =
    reasonCodes.length > 0 &&
    reasonCodes.every((code) => code === 'UPLOAD_RESULT_UNKNOWN')
  const coveredWithinLocal =
    coveredRawSeq === null ||
    (localChangeSeq !== null && coveredRawSeq <= localChangeSeq)
  const unuploadedConsistent =
    rawHasUnuploaded === null
      ? false
      : coveredRawSeq !== null && localChangeSeq !== null
        ? rawHasUnuploaded === (localChangeSeq > coveredRawSeq)
        : localChangeSeq !== null && localChangeSeq > 0
          ? rawHasUnuploaded === true
          : true
  const strictUnknownUpload =
    available &&
    rawStateValid &&
    rawState === 'unknown' &&
    state === 'unknown' &&
    !hasErrorField &&
    onlyUploadUnknownReason &&
    rawUploadUnknown === true &&
    (rawUploading === true || rawUploading === false) &&
    rawRestorePending === false &&
    rawConfigPending === false &&
    !targetUnverified &&
    !coverageIssue &&
    !targetUnconfigured &&
    rawHasUnuploaded !== null &&
    coveredWithinLocal &&
    unuploadedConsistent

  let targetProofCurrent = false
  let coveredChangeSeq: number | null = null
  let confirmedUploadAt: string | null = null
  let adoptedAt: string | null = null
  let historicalConfirmedUploadAt: string | null = null
  let historicalAdoptedAt: string | null = null

  if (strictCovered) {
    state = 'covered'
    targetProofCurrent = true
    coveredChangeSeq = coveredRawSeq
    confirmedUploadAt = confirmedParsed
    adoptedAt = adoptedParsed
  } else if (strictUnuploaded) {
    state = 'unuploaded'
    targetProofCurrent = true
    coveredChangeSeq = coveredRawSeq
    confirmedUploadAt = confirmedParsed
    adoptedAt = adoptedParsed
  } else if (strictUncovered) {
    state = 'uncovered'
    targetProofCurrent = true
  } else if (strictUnknownUpload) {
    state = 'unknown'
    targetProofCurrent = true
    coveredChangeSeq = coveredRawSeq
    confirmedUploadAt = confirmedParsed
    adoptedAt = adoptedParsed
  } else {
    if (state === 'covered' || state === 'unuploaded' || state === 'uncovered') {
      state = 'unknown'
    }
    targetProofCurrent = false
    historicalConfirmedUploadAt = confirmedParsed
    historicalAdoptedAt = adoptedParsed
    if (available && rawStateValid && rawState === 'covered') {
      if (
        localChangeSeq !== null &&
        coveredRawSeq !== null &&
        coveredRawSeq > localChangeSeq
      ) {
        addNotice('确认位置与本机保存位置不一致，待核对。')
      } else if (confirmedParsed === null && adoptedParsed === null) {
        const hasRawTime =
          (typeof value.confirmed_upload_at === 'string' &&
            value.confirmed_upload_at.trim() !== '') ||
          (typeof value.adopted_at === 'string' &&
            value.adopted_at.trim() !== '')
        addNotice(
          hasRawTime ? '确认时间无效，待核对。' : '缺少有效的确认时间，待核对。',
        )
      } else if (
        reasonCodes.length === 0 &&
        lastFailure === null &&
        !hasErrorField
      ) {
        addNotice('覆盖依据不完整，待核对。')
      }
    } else if (
      available &&
      rawStateValid &&
      (rawState === 'unuploaded' || rawState === 'uncovered') &&
      notices.length === 0
    ) {
      addNotice('覆盖依据不完整，待核对。')
    }
  }

  return {
    available,
    state,
    localChangeSeq,
    coveredChangeSeq,
    targetProofCurrent,
    hasUnuploadedChanges,
    confirmedUploadAt,
    adoptedAt,
    historicalConfirmedUploadAt,
    historicalAdoptedAt,
    uploadUnknown,
    uploading,
    restorePending,
    configPending,
    lastLocalBackupAt,
    lastPlanSuccessAt,
    lastFailure,
    notices: notices.slice(0, 4),
  }
}

function verifiedBackupContinuityCovered(view: BackupContinuityView): boolean {
  return (
    view.available &&
    view.state === 'covered' &&
    view.targetProofCurrent &&
    view.hasUnuploadedChanges === false &&
    view.uploadUnknown === false &&
    !view.uploading &&
    !view.restorePending &&
    !view.configPending &&
    view.localChangeSeq !== null &&
    view.coveredChangeSeq !== null &&
    view.localChangeSeq === view.coveredChangeSeq &&
    (view.confirmedUploadAt !== null || view.adoptedAt !== null) &&
    view.lastFailure === null
  )
}

export function describeBackupContinuity(
  view: BackupContinuityView,
  options: { readFailed?: boolean } = {},
): BackupContinuityPresentation {
  const facts: string[] = []
  const unsavedNotice = BACKUP_UNSAVED_INPUT_NOTICE

  if (options.readFailed === true) {
    const history: string[] = []
    const confirmed =
      view.confirmedUploadAt ?? view.historicalConfirmedUploadAt
    const adopted = view.adoptedAt ?? view.historicalAdoptedAt
    if (confirmed) history.push(`确认上传 ${confirmed}`)
    if (adopted) history.push(`可信采用 ${adopted}`)
    if (view.lastLocalBackupAt) {
      history.push(`本地备份成功 ${view.lastLocalBackupAt}`)
    }
    if (view.lastPlanSuccessAt) {
      history.push(`自动计划成功 ${view.lastPlanSuccessAt}`)
    }
    if (history.length > 0) facts.push(`上次读取：${history.join('；')}`)
    return {
      tone: 'warning',
      headline: view.available
        ? '状态读取失败，当前待核对'
        : '暂时无法读取备份状态',
      detail: '当前覆盖情况尚未确认，本机备份与恢复仍可用。',
      facts,
      unsavedNotice,
    }
  }

  const verified = verifiedBackupContinuityCovered(view)
  let tone: BackupContinuityPresentation['tone'] = 'warning'
  let headline = '覆盖状态待核对'
  let detail = ''

  if (!view.available || view.state === 'unavailable') {
    tone = 'info'
    headline = '暂时无法读取备份状态'
    detail = '当前覆盖情况尚未确认，本机备份与恢复仍可用。'
  } else if (view.restorePending || view.state === 'restore_pending') {
    headline = '恢复尚未确认完成，覆盖待核对'
    detail = '请先完成恢复核对。'
  } else if (view.configPending || view.state === 'config_pending') {
    headline = '配置保存尚未确认，覆盖待核对'
    detail = '请重新保存 WebDAV 配置后再核对。'
  } else if (view.state === 'ledger_corrupt') {
    tone = 'error'
    headline = '覆盖记录损坏，覆盖待核对'
    detail = '不会自动重试上传或覆盖。'
  } else if (view.state === 'ledger_unavailable') {
    headline = '覆盖记录不可读，覆盖待核对'
    detail = '本机备份与恢复仍可用。'
  } else if (view.state === 'unconfigured') {
    tone = 'info'
    headline = '尚未配置 WebDAV 目标'
    detail = '仅本机备份仍可使用。'
  } else if (view.state === 'uncovered' && view.targetProofCurrent) {
    headline = '当前 WebDAV 目标尚无确认覆盖'
    detail = '尚无经核实的上传记录。'
  } else if (view.state === 'unuploaded' && view.targetProofCurrent) {
    headline = '有已保存修改未获确认'
  } else if (view.state === 'unknown' && view.targetProofCurrent) {
    const hasUnconfirmed =
      view.hasUnuploadedChanges === true ||
      (view.localChangeSeq !== null &&
        view.coveredChangeSeq !== null &&
        view.localChangeSeq > view.coveredChangeSeq)
    if (view.uploading) {
      detail = hasUnconfirmed
        ? '有已保存修改未获确认；正在上传，结果待核对。'
        : '正在上传，结果待核对。'
    } else {
      detail = hasUnconfirmed
        ? '有已保存修改未获确认；上传结果待核对。'
        : '上传结果待核对。'
    }
  } else if (verified) {
    tone = 'success'
    headline = '本机已保存内容已备份到此 WebDAV 目标'
  } else {
    tone = 'warning'
    headline = '覆盖状态待核对'
    detail = view.notices[0] ?? '覆盖依据不足，待核对。'
  }

  if (view.lastFailure) {
    const at = view.lastFailure.at
    const failureText = `${at ? `${at} · ` : ''}${view.lastFailure.message}`
    if (!detail.includes(view.lastFailure.message)) {
      facts.push(`最近失败：${failureText}`)
    }
  }

  const positions: string[] = []
  if (view.localChangeSeq !== null) {
    positions.push(`本机保存位置：${view.localChangeSeq}`)
  }
  if (view.targetProofCurrent && view.coveredChangeSeq !== null) {
    positions.push(`目标确认位置：${view.coveredChangeSeq}`)
  }
  if (positions.length > 0) facts.push(positions.join('；'))

  if (view.targetProofCurrent) {
    if (view.confirmedUploadAt) {
      facts.push(`最近确认上传：${view.confirmedUploadAt}`)
    }
    if (view.adoptedAt) {
      facts.push(`可信采用：${view.adoptedAt}`)
    }
  } else {
    const history: string[] = []
    if (view.historicalConfirmedUploadAt) {
      history.push(`确认上传 ${view.historicalConfirmedUploadAt}`)
    }
    if (view.historicalAdoptedAt) {
      history.push(`可信采用 ${view.historicalAdoptedAt}`)
    }
    if (history.length > 0) facts.push(`此前记录：${history.join('；')}`)
  }

  if (view.lastLocalBackupAt) {
    facts.push(`本地备份成功：${view.lastLocalBackupAt}`)
  }
  if (view.lastPlanSuccessAt) {
    facts.push(`自动计划成功：${view.lastPlanSuccessAt}`)
  }

  return { tone, headline, detail, facts, unsavedNotice }
}

function continuityBridgeApi(): Record<string, unknown> | null {
  const candidate = (globalThis as { window?: { pywebview?: { api?: unknown } } })
    .window?.pywebview?.api
  return candidate && typeof candidate === 'object'
    ? (candidate as Record<string, unknown>)
    : null
}

function continuityBridgeReader(
  api: Record<string, unknown>,
): (() => unknown) | null {
  if (typeof api.get_backup_continuity_status === 'function') {
    return () =>
      (
        api.get_backup_continuity_status as () => unknown
      ).call(api)
  }
  if (typeof api.get_continuity_status === 'function') {
    return () =>
      (
        api.get_continuity_status as () => unknown
      ).call(api)
  }
  return null
}

export function createBackupContinuityHost(): BackupContinuityHost {
  return {
    async getBackupContinuityStatus() {
      const api = continuityBridgeApi()
      const read = api ? continuityBridgeReader(api) : null
      if (!read) {
        return {
          available: false,
          state: 'unavailable',
          reasons: ['CONTINUITY_BRIDGE_UNAVAILABLE'],
        }
      }
      return await read()
    },
  }
}

export function resolveBackupContinuityHost(
  host: BackupRestoreHost,
): BackupContinuityHost | null {
  const candidate = host as unknown as Partial<BackupContinuityHost>
  if (typeof candidate.getBackupContinuityStatus === 'function') {
    return candidate as BackupContinuityHost
  }
  const api = continuityBridgeApi()
  if (api && continuityBridgeReader(api)) return createBackupContinuityHost()
  return null
}
