/** D3-U U1 update discovery/download state (no install action). */

export interface AppIdentity {
  app_id: string
  app_name: string
  channel: string
  version: string
  build_id: string
  package_format: string
  platform: string
  arch: string
  python: string
  database_revision: string
}

export type UpdateChannel = 'stable' | 'preview'

export type PreviewGrammar = 'listening' | 'test' | 'date' | 'date_indexed'

export type UpdateState =
  | 'disabled'
  | 'unconfigured'
  | 'idle'
  | 'checking'
  | 'up_to_date'
  | 'no_release'
  | 'incomplete'
  | 'switch_unknown'
  | 'available'
  | 'downloading'
  | 'verifying'
  | 'ready'
  | 'cancelled'
  | 'closed'
  | 'failed'

export interface UpdateTarget {
  app_id: string
  channel: string
  version: string
  build_id: string
  platform: string
  arch: string
  package_format: string
  package_size: number
  database_revision: string
  release_notes: string
  published_at: string
}

export interface UpdateProgress {
  downloaded: number
  total: number
  percent: number
}

export interface LastInstallFailure {
  plan_id: string
  target_version: string
  status: 'failed'
  code: string
  updated_at: string
}

export interface UnresolvedInstall {
  target_version: string
  code: string
  updated_at: string
}

export interface UpdateStatus {
  state: UpdateState
  reason: string | null
  current: AppIdentity | null
  target: UpdateTarget | null
  target_helper_grammar?: PreviewGrammar | null
  progress: UpdateProgress
  release_notes: string
  error_code: string | null
  error_message: string | null
  /** True only when the host has a verified package ready to install. */
  install_available: boolean
  helper_version?: string | null
  helper_preview_capabilities?: PreviewGrammar[] | null
  /** Bounded, path-free digest of the earliest still-blocked unknown install. */
  unresolved_install?: UnresolvedInstall | null
  /** Bounded, path-free digest of the latest verified install failure. */
  last_install_failure?: LastInstallFailure | null
  download_available?: boolean
  allow_install?: boolean
  install_block_reason?: string | null
  install_state?: string
  install_plan_id?: string | null
  install_reason?: string | null
  install_result?: {
    status?: string
    code?: string | null
  } | null
  download_id: string | null
  installed_channel?: string
  check_channel?: UpdateChannel | string
  available_channels?: string[]
  channel_switch_available?: boolean
  channel_switch_error?: string | null
}

export const EMPTY_UPDATE_STATUS: UpdateStatus = {
  state: 'idle',
  reason: null,
  current: null,
  target: null,
  progress: { downloaded: 0, total: 0, percent: 0 },
  release_notes: '',
  error_code: null,
  error_message: null,
  install_available: false,
  helper_version: null,
  helper_preview_capabilities: null,
  target_helper_grammar: null,
  unresolved_install: null,
  last_install_failure: null,
  download_id: null,
  install_block_reason: null,
  check_channel: 'stable',
  available_channels: ['stable'],
  channel_switch_available: false,
  channel_switch_error: null,
}

export function updateStateLabel(status: UpdateStatus | null): string {
  switch (status?.state) {
    case 'disabled':
      return '当前源码运行未启用应用更新'
    case 'unconfigured':
      return '更新渠道尚未配置'
    case 'checking':
      return '正在检查更新…'
    case 'up_to_date':
      return '已到该渠道最新版本'
    case 'no_release':
      return status?.check_channel === 'preview'
        ? '尚无预览 Release'
        : '尚无正式 Release'
    case 'incomplete':
      return '更新检查不完整'
    case 'switch_unknown':
      return '切换结果待核对'
    case 'available':
      return '发现新版本'
    case 'downloading':
      return '正在下载更新…'
    case 'verifying':
      return '正在校验完整包…'
    case 'ready':
      return '已下载并校验完成'
    case 'cancelled':
      return '下载已取消'
    case 'closed':
      return '更新已关闭'
    case 'failed':
      return '更新检查或下载失败'
    default:
      return '尚未检查更新'
  }
}

export function isUpdateBusy(status: UpdateStatus | null): boolean {
  return ['checking', 'downloading', 'verifying'].includes(status?.state ?? '')
}

/**
 * A bounded failure digest is shown only when it is a verified failed install
 * for a target the current application has not already reached. It remains
 * independent from the current discovery/download state.
 */
export function effectiveInstallFailure(
  status: UpdateStatus | null,
): LastInstallFailure | null {
  const failure = status?.last_install_failure
  if (
    !failure
    || failure.status !== 'failed'
    || !failure.plan_id
    || !failure.target_version
    || !failure.code
  ) {
    return null
  }
  const currentVersion = status?.current?.version
  if (currentVersion && currentVersion === failure.target_version) return null
  return failure
}

export function installFailureReason(code: string): string {
  switch (code) {
    case 'INSTALL_PACKAGE_PATH_TOO_LONG':
      return '更新包路径过长，更新未完成；请等待修复版，不需要修改注册表或更换安装位置。'
    case 'INSTALL_PACKAGE_IO_ERROR':
      return '更新包读取或解压失败，更新未完成；请先重新检查更新或使用完整安装包，避免反复安装同一个包。'
    case 'INSTALL_PACKAGE_INVALID':
      return '更新包内容校验不通过，更新未完成；请先重新检查更新或使用完整安装包。'
    case 'UPDATE_METADATA_INVALID':
      return '本次更新在独立更新器验证发行清单时停止，当前程序、档案和原有数据未被替换。无需卸载应用或删除档案；建议先做一次完整备份。若保留当前渠道档案，请退出程序后先用当前渠道的完整安装程序覆盖升级更新器（正式版 KGNext-Windows-x64-Setup.exe；预览版 KGNext-Windows-x64-Preview-Setup.exe），再重新检查预览。若要直接安装预览版，请使用预览完整安装程序，并把预览安装视为独立档案，不要与当前渠道档案混用。'
    case 'UPDATE_INSTALL_HELPER_TOO_OLD':
      return '当前安装的独立更新器不能识别本目标的版本编号，应用内安装不会开始，当前程序、档案和数据未被替换。无需卸载或删除档案；建议先备份。请保留当前渠道档案，退出程序后用当前渠道的完整安装程序覆盖升级更新器（正式版 KGNext-Windows-x64-Setup.exe；预览版 KGNext-Windows-x64-Preview-Setup.exe），再重新检查预览；直接安装预览版时使用预览完整安装程序并作为独立档案处理。'
    case 'INSTALL_RESULT_UNKNOWN':
      return '上次安装结果尚未确认：请保留安装目录、更新记录和备份，不要删除或改名安装目录，也不要启动 updates\\staging 中仅用于校验的副本程序。请先完整备份并退出应用，再用当前已安装渠道的完整安装程序覆盖安装（正式版 KGNext-Windows-x64-Setup.exe；预览版 KGNext-Windows-x64-Preview-Setup.exe），重新打开应用并核对“已安装版本”。'
    default:
      return '上次安装未完成；请查看错误代码并重新检查更新后再决定，不要盲目重复安装。'
  }
}

/** Explain the original bounded unknown-install code without guessing more. */
export function unresolvedInstallCodeReason(code: string): string {
  switch (code) {
    case 'INSTALL_PROCESS_EXITED':
      return '新程序在更新器确认启动成功前已退出。'
    case 'INSTALL_READY_TIMEOUT':
      return '等待新程序页面就绪回执超时，时限内未能确认安装完成。'
    case 'INSTALL_PROCESS_UNVERIFIED':
      return '无法核对新程序进程身份，未能确认安装完成。'
    case 'INSTALL_RECEIPT_INVALID':
    case 'INSTALL_RECEIPT_PID_MISMATCH':
    case 'INSTALL_RECEIPT_PROCESS_MISMATCH':
    case 'INSTALL_RECEIPT_EXE_MISMATCH':
    case 'INSTALL_RECEIPT_TARGET_EXE_MISMATCH':
      return '新程序就绪回执不完整或身份不匹配，未能确认安装完成。'
    default:
      return '新程序尚未完成就绪确认。'
  }
}

/**
 * Only a verified incompatible-target state may display the concrete helper
 * version.  A metadata failure alone is not proof that the updater is old, so
 * callers must not infer one from ``helper_version`` being present.
 */
export function installFailureHelperVersion(
  status: UpdateStatus | null,
): string | null {
  const version = status?.helper_version
  if (!version) return null
  if (
    updateTargetNeedsNewHelper(status)
    || status?.install_block_reason === 'UPDATE_INSTALL_HELPER_TOO_OLD'
  ) {
    return version
  }
  return null
}

export function canCheckUpdate(status: UpdateStatus | null): boolean {
  return !isUpdateBusy(status)
}

export function fullInstallerName(channel: string | null | undefined): string {
  return channel === 'preview'
    ? 'KGNext-Windows-x64-Preview-Setup.exe'
    : 'KGNext-Windows-x64-Setup.exe'
}

export function updateTargetNeedsNewHelper(status: UpdateStatus | null): boolean {
  const grammar = status?.target_helper_grammar
  if (!grammar || grammar === 'listening') return false
  const capabilities = status?.helper_preview_capabilities
  if (!Array.isArray(capabilities)) return false
  return !capabilities.includes(grammar)
}

/**
 * True while the install handoff or independent helper is still in progress.
 * These states are not recovery failures and must never prompt an immediate
 * overwrite while the helper is alive.
 */
export function isInstallInProgress(status: UpdateStatus | null): boolean {
  if (!status) return false
  if (['pending', 'bound', 'authorized'].includes(status.install_state ?? '')) {
    return true
  }
  return status.install_reason === 'INSTALL_HELPER_ALIVE'
}

/**
 * True while a previous install result is unknown or needs review.  Checking
 * updates stays available, but downloading/installing must stay blocked even
 * when a stale snapshot still says download_available=true.
 */
export function isInstallUnresolved(status: UpdateStatus | null): boolean {
  if (isInstallInProgress(status)) return false
  return (
    status?.install_state === 'unknown'
    || status?.install_state === 'needs_review'
    || status?.install_reason === 'INSTALL_RESULT_UNKNOWN'
    || status?.install_result?.status === 'unknown'
    || status?.install_result?.code === 'INSTALL_RESULT_UNKNOWN'
  )
}

export function isInstallDownloadBlocked(status: UpdateStatus | null): boolean {
  return isInstallInProgress(status) || isInstallUnresolved(status)
}

export function canDownloadUpdate(status: UpdateStatus | null): boolean {
  return (
    status?.state === 'available'
    && status.download_available !== false
    && !isInstallDownloadBlocked(status)
    && !updateTargetNeedsNewHelper(status)
  )
}

export function canCancelUpdate(status: UpdateStatus | null): boolean {
  return status?.state === 'downloading'
}

export function canRetryUpdate(status: UpdateStatus | null): boolean {
  return (
    status?.state === 'failed'
    || status?.state === 'cancelled'
    || status?.state === 'incomplete'
  )
}

export function updateChannelLabel(channel: string | null | undefined): string {
  if (channel === 'stable') return '正式版'
  if (channel === 'preview') return '预览版'
  return '未知渠道'
}

export function canSwitchUpdateChannel(status: UpdateStatus | null): boolean {
  if (!status || isUpdateBusy(status)) return false
  if (status.channel_switch_available !== true) return false
  const handoff = status.install_state ?? ''
  return !['pending', 'bound', 'authorized', 'unknown', 'needs_review'].includes(
    handoff,
  )
}

export function updateChannelNotice(status: UpdateStatus | null): string | null {
  switch (status?.channel_switch_error) {
    case 'UPDATE_CHANNEL_SWITCH_BUSY':
      return '当前有更新下载、验证或安装交接进行中，暂不能切换检查渠道'
    case 'UPDATE_CHANNEL_PREFERENCE_WRITE':
      return '无法保存检查渠道偏好；本次未切换'
    case 'UPDATE_CHANNEL_UNAVAILABLE':
      return '当前更新源不支持该检查渠道'
    case 'UPDATE_CHANNEL_INVALID':
      return '检查渠道不合法'
    case 'UPDATE_CHANNEL_SWITCH_FAILED':
      return '切换检查渠道失败；当前渠道保持不变'
    default:
      break
  }
  if (status?.reason === 'UPDATE_CHANNEL_SWITCHED') {
    return '已切换检查渠道；请重新检查更新'
  }
  if (status?.reason === 'UPDATE_STABLE_BELOW_INSTALLED') {
    return '已安装预览版高于当前正式渠道；可继续等待匹配或更高的正式版'
  }
  return null
}

export function canInstallUpdate(status: UpdateStatus | null): boolean {
  if (isInstallDownloadBlocked(status)) {
    // An unresolved/in-flight installation must be checked first; a stale
    // "available" flag can never reopen an unsafe in-app install.
    return false
  }
  return (
    status?.state === 'ready'
    && status.install_available === true
    && !updateTargetNeedsNewHelper(status)
  )
}

const INSTALL_REQUESTED_STATES = ['pending', 'bound', 'authorized'] as const

/** True after the host accepted the install intent and before it is final. */
export function isInstallRequested(status: UpdateStatus | null): boolean {
  return INSTALL_REQUESTED_STATES.includes(
    (status?.install_state ?? '') as (typeof INSTALL_REQUESTED_STATES)[number],
  )
}

/** The visible phase, separate from the short state tag. */
export function updatePhaseText(status: UpdateStatus | null): string {
  switch (status?.state) {
    case 'available':
      return '已发现新版本，尚未下载'
    case 'downloading':
      return '正在下载完整包，可随时取消'
    case 'verifying':
      return '下载完成，正在校验完整包（校验期间不能取消）'
    case 'ready':
      return '完整包已下载并校验，尚未发起安装'
    case 'cancelled':
      return '下载已取消，未进入可安装状态'
    case 'failed':
      return '更新未完成，当前程序未改动'
    default:
      return updateStateLabel(status)
  }
}

/** Clear feedback for a requested install, blocked handoff or safe failure. */
export function installHandoffText(status: UpdateStatus | null): string {
  switch (status?.install_state) {
    case 'pending':
    case 'bound':
    case 'authorized':
      return '安装已请求：正在保存并关闭当前应用，随后由独立更新器校验并切换。完成前请勿重复点击；若关闭未完成，本次安装会安全撤销。'
    case 'unknown':
      return '安装结果尚未确认：当前不会再次发起安装。请保留现场，先核对安装记录或使用完整安装程序恢复。'
    case 'needs_review':
      return '上次安装需要核对：当前未开放再次安装，程序和数据不会被自动回滚。请保留现场并使用完整安装程序处理。'
    case 'failed':
      return '上次安装未完成：当前程序已保留；请先重新检查更新，或使用完整安装程序。'
    case 'revoked':
      return '上次安装已安全撤销：当前程序未被替换，可重新检查后再次安装。'
    default:
      return ''
  }
}

export function updateProgressText(status: UpdateStatus | null): string {
  const progress = status?.progress
  const state = status?.state
  if (!progress || progress.total <= 0) {
    if (state === 'available') return '尚未开始下载'
    if (state === 'verifying') return '下载已完成，正在校验完整包…'
    if (state === 'downloading') return '正在连接并准备下载…'
    return '正在准备…'
  }
  if (state === 'verifying') {
    return `下载已完成 ${formatBytes(progress.total)}，正在校验完整包…`
  }
  if (state === 'ready') {
    return `已下载并校验 ${formatBytes(progress.total)}（100%）`
  }
  return `已下载 ${formatBytes(progress.downloaded)} / ${formatBytes(progress.total)}（${progress.percent}%）`
}

export interface UpdateStorageMetrics {
  total_bytes: number
  cleanable_bytes: number
  cleaned_bytes: number
  total_count: number
  cleanable_count: number
  cleaned_count: number
  retained_count: number
}

export interface UpdateStorageSummary extends UpdateStorageMetrics {
  cache: UpdateStorageMetrics
  backups: UpdateStorageMetrics
  busy: boolean
  failed: boolean
}

export interface UpdateStorageResult {
  ok: boolean
  available: boolean
  busy: boolean
  failed: boolean
  reason: string | null
  summary: UpdateStorageSummary | null
}

const STORAGE_METRIC_KEYS = [
  'total_bytes',
  'cleanable_bytes',
  'cleaned_bytes',
  'total_count',
  'cleanable_count',
  'cleaned_count',
  'retained_count',
] as const

function cleanStorageMetrics(raw: unknown): UpdateStorageMetrics | null {
  if (!raw || typeof raw !== 'object') return null
  const source = raw as Record<string, unknown>
  const result = {} as UpdateStorageMetrics
  for (const key of STORAGE_METRIC_KEYS) {
    const value = source[key]
    if (typeof value !== 'number' || !Number.isFinite(value) || value < 0 || !Number.isInteger(value)) {
      return null
    }
    result[key] = value
  }
  return result
}

function cleanStorageSummary(raw: unknown): UpdateStorageSummary | null {
  const top = cleanStorageMetrics(raw)
  if (!top || !raw || typeof raw !== 'object') return null
  const source = raw as Record<string, unknown>
  const cache = cleanStorageMetrics(source.cache)
  const backups = cleanStorageMetrics(source.backups)
  if (!cache || !backups) return null
  if (typeof source.busy !== 'boolean' || typeof source.failed !== 'boolean') return null
  return { ...top, cache, backups, busy: source.busy, failed: source.failed }
}

/** Strictly normalize host storage data; malformed/unknown values are never treated as zero. */
export function normalizeUpdateStorageResult(raw: unknown): UpdateStorageResult {
  if (!raw || typeof raw !== 'object') {
    return {
      ok: false,
      available: false,
      busy: false,
      failed: false,
      reason: 'UPDATE_STORAGE_UNAVAILABLE',
      summary: null,
    }
  }
  const source = raw as Record<string, unknown>
  // Compatibility with a direct C1 summary object.
  if (source.summary === undefined && source.total_bytes !== undefined) {
    const direct = cleanStorageSummary(source)
    if (!direct) {
      return {
        ok: false,
        available: true,
        busy: false,
        failed: true,
        reason: 'UPDATE_STORAGE_FAILED',
        summary: null,
      }
    }
    return {
      ok: !direct.failed && !direct.busy,
      available: true,
      busy: direct.busy,
      failed: direct.failed,
      reason: direct.busy ? 'UPDATE_STORAGE_BUSY' : direct.failed ? 'UPDATE_STORAGE_FAILED' : null,
      summary: direct,
    }
  }
  const summary = source.summary === null || source.summary === undefined
    ? null
    : cleanStorageSummary(source.summary)
  if (source.summary !== null && source.summary !== undefined && summary === null) {
    return {
      ok: false,
      available: source.available === true,
      busy: false,
      failed: true,
      reason: typeof source.reason === 'string' && source.reason ? source.reason : 'UPDATE_STORAGE_FAILED',
      summary: null,
    }
  }
  const reason = typeof source.reason === 'string' && source.reason ? source.reason : null
  const busy = source.busy === true
  const failed = source.failed === true
  const available = source.available === true
  const ok = source.ok === true && !failed && !busy
  return {
    ok,
    available,
    busy,
    failed,
    reason: reason ?? (ok ? null : busy ? 'UPDATE_STORAGE_BUSY' : available ? 'UPDATE_STORAGE_FAILED' : 'UPDATE_STORAGE_UNAVAILABLE'),
    summary,
  }
}

export function formatBytes(value: number): string {
  if (!Number.isFinite(value) || value <= 0) return '0 B'
  if (value < 1024) return `${Math.round(value)} B`
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`
  return `${(value / (1024 * 1024)).toFixed(1)} MB`
}

export function updateErrorText(status: UpdateStatus | null): string {
  if (status?.error_message) return status.error_message
  switch (status?.error_code) {
    case 'UPDATE_CHANNEL_UNCONFIGURED':
      return '更新渠道尚未配置；不影响当前手工使用'
    case 'UPDATE_CONFIG_INVALID':
      return '更新发行配置无效；未联网检查'
    case 'UPDATE_NO_RELEASE':
      return '该检查渠道尚无 Release；不影响本地使用'
    case 'UPDATE_RATE_LIMITED':
      return 'GitHub API 限流或暂时拒绝请求；请稍后重试'
    case 'UPDATE_ASSETS_MISSING':
      return '发现新版，但该 Release 缺少固定更新清单或完整包；暂不可下载'
    case 'UPDATE_PREVIEW_TRUST_PENDING':
      return '已发现预览版；预览下载与安装待签名清单和关闭交接审核后开放'
    case 'UPDATE_CHECK_INCOMPLETE':
      return '预览渠道发布列表未取全；本次检查不完整'
    case 'UPDATE_CHANNEL_SWITCH_UNKNOWN':
      return '切换结果待核对：宿主当前渠道未知，旧目标已暂停'
    case 'UPDATE_STABLE_BELOW_INSTALLED':
      return '已安装预览版高于当前正式渠道；可继续等待匹配或更高的正式版'
    case 'UPDATE_TRUST_UNCONFIGURED':
      return '发现新版，但尚未配置发行公钥；暂不可安全下载'
    case 'UPDATE_TRUST_CONFIG_WRITE':
      return '无法写入更新器信任配置；暂不可安装'
    case 'UPDATE_METADATA_UNTRUSTED':
      return '发行信息签名不可验证；未下载'
    case 'UPDATE_METADATA_INVALID':
      return '发行信息不完整或版本不兼容；未下载'
    case 'UPDATE_PACKAGE_MISMATCH':
      return '下载包大小或摘要与发行信息不符；未进入可安装状态'
    case 'UPDATE_PACKAGE_INVALID':
      return '下载包结构或清单不合法；未进入可安装状态'
    case 'UPDATE_INSTALL_HELPER_TOO_OLD':
      return '当前独立更新器不能识别本目标的版本编号；应用内安装不会开始，请使用完整安装程序'
    case 'UPDATE_STAGING_UNSAFE':
      return '更新暂存路径包含链接或重解析点；已拒绝写入'
    case 'UPDATE_STAGING_UNAVAILABLE':
      return '更新暂存目录不可用；已拒绝下载'
    case 'UPDATE_STAGING_OVERLAP':
      return '更新暂存目录与数据或凭据目录重叠；已拒绝下载'
    case 'UPDATE_DOWNLOAD_TIMEOUT':
      return '下载读取超时；未进入可安装状态'
    case 'UPDATE_CANCELLED':
      return '下载已取消'
    default:
      return '更新检查或下载失败，请稍后重试'
  }
}
