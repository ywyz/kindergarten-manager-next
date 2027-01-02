/**
 * WD4 workbench status domain: conservative normalization, local display time
 * formatting, explicit confirmation state, unsaved-input synchronization and
 * bounded status polling control. No paths, accounts, URLs, raw IDs or host
 * error strings are rendered; every visible text is selected from a fixed
 * whitelist by normalized state/reason. All action payloads use closed
 * values/opaque bindings.
 */

export const WORKBENCH_ADR_NOTICE =
  '当前 WebDAV 目录是否为私有备份空间需要你核实：同一目录的访问者可能看到备份时间、大小、设备代号，并可能看到多次关联记录；发现外部版本线索只作提示，来源仍须人工核对，不会自动接续。确认目标许可只记录你同意将该目录用于本机备份与接续核对，不会自动上传、下载或恢复，也不会停用已启用的自动备份计划；检查、上传和下载会产生网络流量，本机保存与恢复不受影响。WebDAV 连通性不是身份认证。'

export const WORKBENCH_STATUS_REFRESH_MS = 10000
export const WORKBENCH_UNSAVED_RECHECK_MS = 1200
export const WORKBENCH_UNSAVED_BACKOFF_BASE_MS = 1000
export const WORKBENCH_UNSAVED_BACKOFF_MAX_MS = 10000

export interface WorkbenchParallelNotice {
  code: string
  text: string
}

export interface WorkbenchActionOffer {
  available: boolean
  binding: string | null
}

export interface WorkbenchActions {
  manualCheck: WorkbenchActionOffer
  targetConsent: WorkbenchActionOffer
  emptyTargetRoot: WorkbenchActionOffer
  verifyRemote: WorkbenchActionOffer
  continueWork: WorkbenchActionOffer
}

export interface WorkbenchRelationView {
  classification: string
  reason: string
  branchCount: number
}

export interface WorkbenchFailureView {
  at: string | null
  message: string
}

export interface BackupWorkbenchView {
  available: boolean
  configured: boolean
  consented: boolean
  emptyRootConfirmed: boolean
  hasTrustedBase: boolean
  scopeCode: string | null
  mainStatus: string
  mainText: string
  mainDetail: string
  parallel: WorkbenchParallelNotice[]
  localChangeSeq: number | null
  coveredChangeSeq: number | null
  hasUnuploadedChanges: boolean | null
  hasUnsavedInput: boolean
  uploadUnknown: boolean
  uploading: boolean
  packageVerifiedWaitingDescriptor: boolean
  descriptorPending: boolean
  relationPending: boolean
  restorePending: boolean
  configPending: boolean
  offline: boolean
  recoveryRequired: boolean
  firstBackupRequired: boolean
  lastConfirmedUploadAt: string | null
  lastConfirmedUploadTrigger: 'manual' | 'scheduled' | null
  adoptedAt: string | null
  lastLocalBackupAt: string | null
  lastPlanSuccessAt: string | null
  lastLocalSaveAt: string | null
  lastCheckAt: string | null
  lastCheckCompletedAt: string | null
  lastCheckState: string
  lastCheckResult: string
  lastCheckResultText: string
  lastCheckReason: string | null
  lastFailure: WorkbenchFailureView | null
  relation: WorkbenchRelationView | null
  checkId: string | null
  firstBackupRequiredFlag: boolean
  viewRevision: string
  actions: WorkbenchActions
}

export interface BackupWorkbenchHost {
  getBackupWorkbenchStatus(): Promise<unknown>
  setBackupWorkbenchUnsavedInput(input: {
    seq: number
    unsavedInput: boolean
    pageTicket: string
  }): Promise<unknown>
  startBackupWorkbenchCheck(): Promise<unknown>
  confirmBackupWorkbenchTargetConsent(input: {
    confirmed: true
    binding: string
  }): Promise<unknown>
  confirmBackupWorkbenchEmptyTargetRoot(input: {
    confirmed: true
    binding: string
  }): Promise<unknown>
  verifyBackupWorkbenchRemote?(input: {
    binding: string
    password?: string | null
  }): Promise<unknown>
  startBackupWorkbenchContinuation?(input: {
    binding: string
  }): Promise<unknown>
}

export interface BackupWorkbenchState {
  view: BackupWorkbenchView | null
  loading: boolean
  readFailed: boolean
  busyAction: 'check' | 'consent' | 'empty' | 'verify' | 'continue' | null
  actionNotice: string
  actionError: string
  unsavedInput: boolean
  pageReady: boolean
}

const MAIN_TEXTS: Record<string, string> = {
  maintenance_blocked: '升级或恢复尚未核验，已暂停写入',
  config_pending: '目标配置保存尚未确认，已暂停写入',
  ledger_corrupt: '本机覆盖记录损坏，已暂停写入与自动发布',
  ledger_unavailable: '本机覆盖记录不可读，已暂停写入与自动发布',
  unconfigured: '尚未配置 WebDAV',
  no_trusted_base: '请选择接续来源',
  upload_unknown: '上次上传结果待核对',
  diverged: '两边都有修改，请先保留两份',
  external_clue: '可能有新版本，请核对',
  remote_successor: '另一台电脑有新版本',
  local_unuploaded: '本机有修改未上传',
  relation_unknown: '版本关系待核对',
  checking: '正在检查远端备份',
  offline: '当前离线，可继续在本机工作',
  uploading: '正在上传已保存的版本',
  covered: '本机已保存内容已备份到此目标',
  first_backup_required: '请先完成首次手动备份',
  unavailable: '暂时无法读取备份状态',
}

const MAIN_DETAILS: Record<string, string> = {
  maintenance_blocked: '上次升级或恢复尚未核验，请先查看保护说明；当前暂停写入。',
  config_pending: '目标配置保存尚未确认；请重新保存配置并核对。',
  ledger_corrupt: '本机覆盖记录损坏，已暂停自动发布；请保留现场并核对。',
  ledger_unavailable: '本机覆盖记录不可读，已暂停自动发布；请核对权限或重新打开。',
  unconfigured: '本机备份与恢复仍可使用；配置 WebDAV 后才可选择接续来源。',
  no_trusted_base: '尚无已核实的基准点；请先核对当前目标并选择接续来源，不会自动发布。',
  upload_unknown: '上次上传结果尚未核验；历史成功记录与未上传修改会分别保留。',
  diverged: '本机与远端都有修改或存在多个分支；请先分别保留两份。',
  external_clue: '仅发现尚未核实的远端版本线索；请点击“核对来源”显式核实，不会自动确认后继。',
  remote_successor: '发现可信唯一后继；点击“接续工作”可直接下载并进入预览，不会自动安装。',
  local_unuploaded: '本机已保存位置有修改尚未被当前目标有效覆盖；可手动备份或另存本地。',
  relation_unknown: '版本关系或原件尚未核对完整；请手动预览、重查或输入备份密码。',
  checking: '本机仍可继续工作，稍后会自动刷新检查结果。',
  offline: '远端情况尚未核实；可继续本机工作，网络恢复后重新检查。',
  uploading: '上传中产生的新修改会另行显示。',
  covered: '仅表示本机当前已保存内容已被该目标核对覆盖，不代表其他电脑已收到。',
  first_backup_required:
    '当前空目录起点已核验，尚无成功 WebDAV 上传记录；请完成首次手动备份后再核对。',
  unavailable: '本机备份与恢复仍可使用；请稍后刷新状态。',
}

const REASON_DETAILS: Record<string, string> = {
  PACKAGE_UNVERIFIED: '发现尚未核实的远端版本线索，请核对来源，不会自动确认后继。',
  REMOTE_CONTENT_UNVERIFIED: '远端内容尚未核验，请核对来源或输入备份密码后重查。',
  UNVERIFIED_DISCOVERY: '仅发现外部线索，请核对来源，不会自动确认后继。',
  BASE_UNVERIFIED: '本机基准点或原件尚未核实，请重新核对。',
  BASE_MISSING: '尚未找到可信基准点，请选择接续来源或核对原件。',
  COVERAGE_MISSING: '覆盖范围尚未确认，请核对本机与远端记录。',
  COVERAGE_BASE_MISMATCH: '覆盖位置与可信基准不一致，请重新核对。',
  BASE_AHEAD_OF_LOCAL: '可信基准晚于本机保存位置，请核对当前档案。',
  TREE_INCOMPLETE: '版本来源关系不完整，请核对原件。',
  LOCAL_BRANCH_CONFLICT: '本机存在多个无法合并的来源分支，请核对原件。',
  SEEN_BRANCH_UNVERIFIED: '此前见过的分支尚未核实，请重新核对完整集合。',
  OWN_POINT_UNVERIFIED: '本机已发布点尚未核实，请重新核对。',
  DESCRIPTOR_MISSING: '远端版本缺少接续说明，请手动核对原件。',
  DESCRIPTOR_INVALID: '远端接续说明不合法，已忽略，请手动核对原件。',
  DESCRIPTOR_MISMATCH: '远端接续说明与原件不一致，请核对原件。',
  DESCRIPTOR_REJECTED: '远端接续说明未通过核对，请手动核对原件。',
  PACKAGE_DESCRIPTOR_MISSING: '存在没有接续说明的远端包，请核对来源。',
  ORPHAN_DESCRIPTOR: '存在孤立的接续说明，已忽略，请核对原件。',
  REMOTE_SIZE_MISMATCH: '远端包大小与已核记录不一致，请重新核对。',
  LISTING_DUPLICATE_OBJECT: '远端列表存在重复对象，请核对原件。',
  LISTING_INCOMPLETE: '远端列表不完整，请重新检查。',
  TRUNCATED_OVER_200: '远端列表超过上限，无法确认完整关系，请手动核对。',
  CONSENT_REQUIRED: '尚未取得当前目标许可，请先确认后核对。',
  BOTH_MODIFIED: '两边都有修改，请先保留两份。',
  MULTIPLE_BRANCHES: '存在多个来源分支，请先保留两份。',
  UNSAVED_INPUT: '还有输入未保存；未保存输入不会进入备份，请先保存。',
  UNIQUE_SUCCESSOR: '已核实唯一后继，可接续工作。',
}

const PARALLEL_TEXTS: Record<string, string> = {
  unsaved_input: '还有输入未保存',
  unuploaded: '本机仍有修改未上传',
  uploading: '正在上传已保存的版本',
  upload_unknown: '上次上传结果待核对',
  offline: '当前离线，远端情况未核实',
  verified_package_info: '备份已上传，接续信息待核对',
  diverged: '两边都有修改，请先保留两份',
}

const FAILURE_TEXTS: Record<string, string> = {
  CONTINUITY_PROOF_MISMATCH: '上传内容核对不一致',
  CONTINUITY_ADOPTION_UNVERIFIED: '恢复采用尚未核实',
  CONTINUITY_SCOPE_CHANGED: '目标已变化，本次未计入',
  CONTINUITY_RESULT_STALE: '结果已过期，未计入',
  CONTINUITY_LEDGER_WRITE_FAILED: '覆盖记录未保存',
  BACKUP_UPLOAD_UNKNOWN: '上传结果待核对',
  BACKUP_UPLOAD_UNVERIFIED: '上传结果待核对',
  BACKUP_UPLOAD_SIZE_ONLY: '仅确认文件大小，结果待核对',
  BACKUP_UPLOAD_PROOF_INVALID: '上传证明不完整，结果待核对',
  WEBDAV_VERSION_COLLISION: '远端版本冲突，结果待核对',
  WEBDAV_DESCRIPTOR_UPLOAD_FAILED: '接续说明尚未保存',
  WEBDAV_DESCRIPTOR_UNVERIFIED: '接续说明尚未核实',
  HOST_RETIRED: '维护服务已退休，本次未计入',
  WEBDAV_UPLOAD_FAILED: '远端上传未确认成功',
  WEBDAV_VERIFY_FAILED: '远端内容核对不一致',
  WEBDAV_SIZE_LIMIT: '备份大小超过限制',
  BACKUP_FAILED: '备份未确认成功',
  OPERATION_FAILED: '操作未确认成功',
}

const ACTION_ERROR_TEXTS: Record<string, string> = {
  BRIDGE_NOT_READY: '页面尚未完成桥接握手，请稍后重试。',
  HOST_RETIRED: '宿主已退休，请重新打开应用。',
  HOST_SWITCHING: '正在切换档案，请稍后再试。',
  HOST_CLOSING: '窗口正在关闭，已拒绝新的操作。',
  HOST_CORE_UNAVAILABLE: '维护服务尚未就绪，请稍后再试。',
  MAINTENANCE_ACTIVE: '维护或恢复尚未完成，请稍后再试。',
  MAINTENANCE_UNAVAILABLE: '暂时无法确认维护状态，请稍后再试。',
  INVALID_PAYLOAD: '请求内容不合法，请刷新状态后重试。',
  INVALID_PAGE_BINDING: '页面绑定已失效，请刷新状态后重试。',
  STALE_UNSAVED_SEQUENCE: '未保存状态已被更新的请求覆盖。',
  WORKBENCH_CONFIRMATION_INVALID: '确认已失效，请关闭后刷新状态再重试。',
  WORKBENCH_ACTION_FAILED: '操作未完成，请刷新状态后重试。',
  WORKBENCH_STATUS_UNAVAILABLE: '暂时无法读取备份状态，请稍后重试。',
  WEBDAV_SCOPE_CHANGED: '当前目标或配置已变化，请刷新状态后重试。',
  WEBDAV_ROOT_UNVERIFIED: '远端空目录尚未核实，请重新检查。',
  WEBDAV_CONSENT_REQUIRED: '需先完成当前目标确认。',
  WEBDAV_CHECK_UNAVAILABLE: '当前档案或目标尚未核实，请刷新状态后重试。',
  WEBDAV_UNAVAILABLE: '本机未启用 WebDAV 备份。',
  WEBDAV_NOT_CONFIGURED: '尚未配置 WebDAV。',
  CONTINUITY_LEDGER_UNAVAILABLE: '本机接续记录不可用，请核对后再试。',
  CONTINUITY_RESTORE_PENDING: '恢复尚未确认完成，请先完成恢复核对。',
  CONTINUITY_CONFIG_PENDING: '目标配置保存尚未确认，请重新保存配置。',
  RECOVERY_REQUIRED: '上次恢复需要处理，请重启应用。',
  PASSWORD_REQUIRED: '请输入创建备份时使用的密码。',
  CONTINUITY_UNSAVED_INPUT: '还有输入未保存，请先保存或处理后再继续。',
  CONTINUITY_CHOICE_STALE: '候选已变化，请刷新状态后重新核对。',
  CONTINUITY_SCOPE_CHANGED: '当前档案或目标已变化，请刷新状态后重试。',
  RESTORE_BUSY: '已有维护操作正在进行，请稍后再试。',
  WEBDAV_CHECK_BLOCKED: '无法核对远端内容，请稍后重新检查。',
  WORKBENCH_SHORTCUT_UNAVAILABLE: '当前宿主不支持快捷核对或接续，请使用原有手动恢复流程。',
}

const STATUS_VALUES = new Set(Object.keys(MAIN_TEXTS))
const CHECK_STATES = new Set([
  'not_started',
  'pending',
  'checking',
  'retry_wait',
  'complete',
  'blocked',
  'error',
  'cancelled',
  'invalidated',
  'unknown',
])
const CHECK_RESULTS = new Set([
  'not_started',
  'checking',
  'safe_same_source',
  'needs_wd3',
  'blocked',
  'list_incomplete',
  'auth_failed',
  'collection_missing',
  'timeout',
  'offline',
  'response_invalid',
  'retry_exhausted',
  'error',
  'worker_start_failed',
  'invalidated',
  'cancelled',
  'unknown',
])
const RELATION_CLASSES = new Set([
  'unknown',
  'covered',
  'local_changed',
  'remote_successor',
  'diverged',
])
// Check reasons that can legitimately accompany a same-source safe check.
const SAFE_SAME_SOURCE_REASONS = new Set([
  'COVERED',
  'LOCAL_CHANGED',
  'EXPLICIT_SAFE_RELATION',
  'TEACHER_CONTINUE_LOCAL',
  'EMPTY_ROOT_CONFIRMED',
])
const CHECK_STARTED_NOTICE = '已开始检查远端备份，稍后自动刷新结果。'
const EMPTY_ROOT_CHECK_NOTICE = '已确认空目录起点，正在重新检查远端备份。'
const CONTROL = /[\u0000-\u001f\u007f]/
const TOKEN = /^[A-Za-z0-9_-]{8,128}$/
const CODE = /^[A-Z][A-Z0-9_]{1,79}$/
const SCOPE_CODE = /^scope_[0-9a-f]{12,64}$/
const VIEW_REVISION = /^rev_[A-Za-z0-9_-]{1,96}$/
const ISO_TIME =
  /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,9}))?)?(Z|[+-]\d{2}:\d{2})$/

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function safeText(value: unknown, max = 240): string {
  if (typeof value !== 'string') return ''
  const text = value.trim()
  if (!text || text.length > max || CONTROL.test(text)) return ''
  if (/[a-z]+:\/\//i.test(text) || /(?:^|[\s("'`])[a-z]:[\\/]/i.test(text)) return ''
  if (/\\\\|\\[a-z0-9._-]+\\/i.test(text)) return ''
  return text
}

function safeCode(value: unknown, max = 80): string | null {
  if (typeof value !== 'string') return null
  const text = value.trim()
  if (!text || text.length > max || !CODE.test(text)) return null
  return text
}

function safeSeq(value: unknown): number | null {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
    ? value
    : null
}

function safeBool(value: unknown): boolean {
  return value === true
}

function isLeapYear(year: number): boolean {
  return year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0)
}

function daysInMonth(year: number, month: number): number {
  const lengths = [
    31,
    isLeapYear(year) ? 29 : 28,
    31,
    30,
    31,
    30,
    31,
    31,
    30,
    31,
    30,
    31,
  ]
  return lengths[month - 1] ?? 0
}

function parseInstant(value: unknown): Date | null {
  if (typeof value !== 'string') return null
  const text = value.trim()
  if (!text || text.length > 64) return null
  const match = ISO_TIME.exec(text)
  if (!match) return null
  const year = Number(match[1])
  const month = Number(match[2])
  const day = Number(match[3])
  const hour = Number(match[4])
  const minute = Number(match[5])
  const second = Number(match[6] ?? '0')
  if (year < 1 || year > 9999 || month < 1 || month > 12) return null
  if (day < 1 || day > daysInMonth(year, month)) return null
  if (hour > 23 || minute > 59 || second > 59) return null
  const zone = match[8]
  if (zone !== 'Z') {
    const offsetHours = Number(zone.slice(1, 3))
    const offsetMinutes = Number(zone.slice(4, 6))
    if (offsetHours > 14 || offsetMinutes > 59) return null
    if (offsetHours === 14 && offsetMinutes !== 0) return null
  }
  const fraction = (match[7] ?? '').slice(0, 3).padEnd(3, '0')
  const iso = `${match[1]}-${match[2]}-${match[3]}T${match[4]}:${match[5]}:${String(second).padStart(2, '0')}.${fraction}${zone}`
  const date = new Date(iso)
  return Number.isNaN(date.getTime()) ? null : date
}

/** Display local date/hour/minute with an explicit UTC offset. */
export function formatWorkbenchTime(value: unknown): string | null {
  const date = parseInstant(value)
  if (!date) return null
  const pad = (part: number) => String(part).padStart(2, '0')
  const year = date.getFullYear()
  const month = pad(date.getMonth() + 1)
  const day = pad(date.getDate())
  const hour = pad(date.getHours())
  const minute = pad(date.getMinutes())
  const offset = -date.getTimezoneOffset()
  const sign = offset >= 0 ? '+' : '-'
  const abs = Math.abs(offset)
  const zone = `UTC${sign}${pad(Math.floor(abs / 60))}:${pad(abs % 60)}`
  return `${year}-${month}-${day} ${hour}:${minute}（${zone}）`
}

export function formatWorkbenchClock(value: unknown): string | null {
  return formatWorkbenchTime(value)
}

function actionOffer(raw: unknown): WorkbenchActionOffer {
  if (!isRecord(raw) || raw.available !== true) {
    return { available: false, binding: null }
  }
  if (raw.binding === undefined || raw.binding === null) {
    return { available: true, binding: null }
  }
  if (typeof raw.binding !== 'string' || !TOKEN.test(raw.binding)) {
    return { available: false, binding: null }
  }
  return { available: true, binding: raw.binding }
}

function boundActionOffer(raw: unknown): WorkbenchActionOffer {
  if (
    !isRecord(raw) ||
    raw.available !== true ||
    typeof raw.binding !== 'string' ||
    !TOKEN.test(raw.binding)
  ) {
    return { available: false, binding: null }
  }
  return { available: true, binding: raw.binding }
}

function normalizeActions(raw: unknown): WorkbenchActions {
  const value = isRecord(raw) ? raw : {}
  const manual = isRecord(value.manual_check)
    ? value.manual_check
    : isRecord(value.manualCheck)
      ? value.manualCheck
      : {}
  return {
    manualCheck: actionOffer(manual),
    targetConsent: actionOffer(
      isRecord(value.target_consent)
        ? value.target_consent
        : value.targetConsent,
    ),
    emptyTargetRoot: actionOffer(
      isRecord(value.empty_target_root)
        ? value.empty_target_root
        : value.emptyTargetRoot,
    ),
    verifyRemote: boundActionOffer(
      isRecord(value.verify_remote)
        ? value.verify_remote
        : value.verifyRemote,
    ),
    continueWork: boundActionOffer(
      isRecord(value.continue_work)
        ? value.continue_work
        : value.continueWork,
    ),
  }
}

function normalizeFailure(raw: unknown): WorkbenchFailureView | null {
  if (!isRecord(raw)) return null
  const rawCode = safeCode(raw.code, 80)
  const code = rawCode && FAILURE_TEXTS[rawCode] ? rawCode : 'OPERATION_FAILED'
  return {
    at: formatWorkbenchTime(raw.at),
    message: FAILURE_TEXTS[code] ?? FAILURE_TEXTS.OPERATION_FAILED,
  }
}

function normalizeRelation(raw: unknown): WorkbenchRelationView | null {
  if (!isRecord(raw)) return null
  const classification =
    typeof raw.classification === 'string' &&
    RELATION_CLASSES.has(raw.classification)
      ? raw.classification
      : null
  if (!classification) return null
  const rawReason = safeCode(raw.reason, 80)
  const reason = rawReason && rawReason in REASON_DETAILS ? rawReason : 'UNKNOWN'
  const branchCount = safeSeq(raw.branch_count) ?? 0
  return { classification, reason, branchCount }
}

/** Fixed Chinese label for a whitelisted check state/result pair. */
export function workbenchCheckResultText(
  state: string,
  result: string,
  reason?: string | null,
): string {
  if (state === 'pending' || state === 'checking' || state === 'retry_wait') {
    return '正在检查远端备份'
  }
  if (
    result === 'needs_wd3' &&
    reason === 'UNIQUE_SUCCESSOR' &&
    (state === 'blocked' || state === 'complete')
  ) {
    return '已核实唯一后继，可接续工作'
  }
  if (state === 'complete') {
    switch (result) {
      case 'safe_same_source':
        return '核对到同一来源，未发现冲突'
      case 'needs_wd3':
        return '需要接续核对'
      case 'blocked':
        return '检查受阻，需处理后核对'
      case 'list_incomplete':
        return '远端列表不完整'
      case 'auth_failed':
        return 'WebDAV 认证失败'
      case 'collection_missing':
        return '未找到 WebDAV 目录'
      case 'timeout':
        return '检查超时'
      case 'offline':
        return '检查时离线'
      case 'response_invalid':
        return '远端响应异常'
      case 'retry_exhausted':
        return '重试次数已用尽'
      case 'error':
        return '检查失败'
      case 'worker_start_failed':
        return '未能开始检查'
      case 'invalidated':
        return '检查结果已过期'
      case 'cancelled':
        return '检查已取消'
      default:
        return '检查结果待核对'
    }
  }
  switch (state) {
    case 'blocked':
      return '检查受阻，需处理后核对'
    case 'error':
      return '检查失败'
    case 'cancelled':
      return '检查已取消'
    case 'invalidated':
      return '检查结果已过期'
    case 'not_started':
      return '尚未检查'
    default:
      return '检查结果待核对'
  }
}

function emptyActions(): WorkbenchActions {
  return {
    manualCheck: { available: false, binding: null },
    targetConsent: { available: false, binding: null },
    emptyTargetRoot: { available: false, binding: null },
    verifyRemote: { available: false, binding: null },
    continueWork: { available: false, binding: null },
  }
}

export function unavailableWorkbenchView(
  reason: 'unreadable' | 'old_host' | 'read_failed' = 'unreadable',
): BackupWorkbenchView {
  const detail =
    reason === 'old_host'
      ? '当前宿主尚未提供新的工作台状态；原有本地备份、恢复和手动备份入口仍可使用。'
      : reason === 'read_failed'
        ? '当前备份状态待核对，本机备份与恢复仍可用。'
        : '当前备份状态尚未确认，本机备份与恢复仍可用。'
  return {
    available: false,
    configured: false,
    consented: false,
    emptyRootConfirmed: false,
    hasTrustedBase: false,
    scopeCode: null,
    mainStatus: 'unavailable',
    mainText: MAIN_TEXTS.unavailable,
    mainDetail: detail,
    parallel: [],
    localChangeSeq: null,
    coveredChangeSeq: null,
    hasUnuploadedChanges: null,
    hasUnsavedInput: false,
    uploadUnknown: false,
    uploading: false,
    packageVerifiedWaitingDescriptor: false,
    descriptorPending: false,
    relationPending: false,
    restorePending: false,
    configPending: false,
    offline: false,
    recoveryRequired: false,
    firstBackupRequired: false,
    lastConfirmedUploadAt: null,
    lastConfirmedUploadTrigger: null,
    adoptedAt: null,
    lastLocalBackupAt: null,
    lastPlanSuccessAt: null,
    lastLocalSaveAt: null,
    lastCheckAt: null,
    lastCheckCompletedAt: null,
    lastCheckState: 'not_started',
    lastCheckResult: 'not_started',
    lastCheckResultText: workbenchCheckResultText('not_started', 'not_started'),
    lastCheckReason: null,
    lastFailure: null,
    relation: null,
    checkId: null,
    firstBackupRequiredFlag: false,
    viewRevision: `unavailable-${reason}`,
    actions: emptyActions(),
  }
}

function derivedParallel(
  flags: {
    unsavedInput: boolean
    hasUnuploadedChanges: boolean | null
    uploading: boolean
    uploadUnknown: boolean
    offline: boolean
    packageVerifiedWaitingDescriptor: boolean
    relationClassification: string | null
  },
  status: string,
): WorkbenchParallelNotice[] {
  const codes: string[] = []
  const add = (code: string) => {
    if (!codes.includes(code)) codes.push(code)
  }
  if (flags.unsavedInput) add('unsaved_input')
  if (flags.hasUnuploadedChanges === true && status !== 'local_unuploaded') {
    add('unuploaded')
  }
  if (flags.uploading && status !== 'uploading') add('uploading')
  if (flags.uploadUnknown && status !== 'upload_unknown') add('upload_unknown')
  if (flags.offline && status !== 'offline') add('offline')
  if (flags.packageVerifiedWaitingDescriptor) add('verified_package_info')
  if (flags.relationClassification === 'diverged' && status !== 'diverged') {
    add('diverged')
  }
  return codes
    .filter((code) => Object.prototype.hasOwnProperty.call(PARALLEL_TEXTS, code))
    .map((code) => ({ code, text: PARALLEL_TEXTS[code] }))
}

/**
 * Normalize the restricted host workbench DTO conservatively. Unknown status or
 * malformed values never become a success/coverage claim and raw fields/texts
 * are never copied through.
 */
export function normalizeBackupWorkbenchStatus(
  raw: unknown,
): BackupWorkbenchView {
  if (!isRecord(raw) || raw.available !== true) {
    const reason =
      isRecord(raw) &&
      isRecord(raw.error) &&
      raw.error.code === 'HOST_CORE_UNAVAILABLE'
        ? 'old_host'
        : 'unreadable'
    return unavailableWorkbenchView(reason)
  }
  const rawStatus = safeText(raw.main_status, 48)
  let status =
    rawStatus && STATUS_VALUES.has(rawStatus) ? rawStatus : 'relation_unknown'
  if (status === 'unavailable') status = 'relation_unknown'

  const configured = raw.configured === true
  const consented = raw.consented === true
  const emptyRootConfirmed = raw.empty_root_confirmed === true
  const hasTrustedBase = raw.has_trusted_base === true
  const scopeCodeRaw = safeText(raw.scope_code, 96)
  const scopeCode = SCOPE_CODE.test(scopeCodeRaw) ? scopeCodeRaw : null
  const revisionRaw = safeText(raw.view_revision, 96)
  const revision = VIEW_REVISION.test(revisionRaw)
    ? revisionRaw
    : 'rev-unavailable'
  const checkIdRaw = raw.check_id
  const checkId =
    typeof checkIdRaw === 'string' && TOKEN.test(checkIdRaw)
      ? checkIdRaw
      : null
  const checkStateRaw = safeText(raw.last_check_state, 32)
  const checkState = CHECK_STATES.has(checkStateRaw)
    ? checkStateRaw
    : raw.last_check_state === undefined
      ? 'not_started'
      : 'unknown'
  const checkResultRaw = safeText(raw.last_check_result, 48)
  const checkResult = CHECK_RESULTS.has(checkResultRaw)
    ? checkResultRaw
    : raw.last_check_result === undefined
      ? 'not_started'
      : 'unknown'
  const checkCompletedAt = formatWorkbenchTime(raw.last_check_completed_at)
  const checkAt = formatWorkbenchTime(raw.last_check_at)
  const checkCompleteSafe =
    checkState === 'complete' &&
    checkResult === 'safe_same_source' &&
    checkCompletedAt !== null
  const relation = normalizeRelation(raw.relation)
  const relationClassification = relation?.classification ?? null
  const localChangeSeq = safeSeq(raw.local_change_seq)
  const coveredChangeSeq = safeSeq(raw.covered_change_seq)
  const hasUnuploadedChanges =
    typeof raw.has_unuploaded_changes === 'boolean'
      ? raw.has_unuploaded_changes
      : null
  const unsavedInput = raw.has_unsaved_input === true
  const uploadUnknown = safeBool(raw.upload_unknown)
  const uploading = safeBool(raw.uploading)
  const packageVerifiedWaitingDescriptor = safeBool(
    raw.package_verified_waiting_descriptor,
  )
  const descriptorPending = safeBool(raw.descriptor_pending)
  const relationPending = safeBool(raw.relation_pending)
  const restorePending = safeBool(raw.restore_pending)
  const configPending = safeBool(raw.config_pending)
  const offline = safeBool(raw.offline)
  const recoveryRequired = safeBool(raw.recovery_required)
  const checking = checkState === 'checking' || checkState === 'pending' || checkState === 'retry_wait'
  const failure = normalizeFailure(raw.last_failure)
  const unattributableStatus =
    status === 'maintenance_blocked' ||
    status === 'config_pending' ||
    status === 'ledger_corrupt' ||
    status === 'ledger_unavailable' ||
    status === 'unconfigured'
  const attributableTarget =
    configured &&
    scopeCode !== null &&
    revision !== 'rev-unavailable' &&
    !restorePending &&
    !configPending &&
    !recoveryRequired &&
    !unattributableStatus
  const riskFlagsClean =
    raw.upload_unknown === false &&
    raw.uploading === false &&
    raw.package_verified_waiting_descriptor === false &&
    raw.descriptor_pending === false &&
    raw.relation_pending === false &&
    raw.restore_pending === false &&
    raw.config_pending === false &&
    raw.offline === false &&
    raw.recovery_required === false
  const rawCheckReasonValue = raw.last_check_reason
  const checkReasonCompatible =
    rawCheckReasonValue === undefined ||
    rawCheckReasonValue === null ||
    (typeof rawCheckReasonValue === 'string' &&
      SAFE_SAME_SOURCE_REASONS.has(rawCheckReasonValue.trim()))
  const rawRelation = isRecord(raw.relation) ? raw.relation : null
  const rawBranchCount = rawRelation?.branch_count
  const relationBranchCompatible =
    typeof rawBranchCount === 'number' &&
    Number.isSafeInteger(rawBranchCount) &&
    rawBranchCount >= 0 &&
    rawBranchCount <= 1
  const rawRelationReasonValue = rawRelation?.reason
  const relationReasonCompatible =
    rawRelationReasonValue === undefined ||
    rawRelationReasonValue === null ||
    (typeof rawRelationReasonValue === 'string' &&
      (rawRelationReasonValue.trim() === 'UNKNOWN' ||
        SAFE_SAME_SOURCE_REASONS.has(rawRelationReasonValue.trim())))
  const parsedUploadAt = attributableTarget
    ? formatWorkbenchTime(raw.last_confirmed_upload_at)
    : null
  const parsedAdoptedAt = attributableTarget
    ? formatWorkbenchTime(raw.adopted_at)
    : null
  const hasSameGenerationEvidence =
    parsedUploadAt !== null || parsedAdoptedAt !== null

  const fallbackStatus = (): string => {
    if (recoveryRequired || restorePending) return 'maintenance_blocked'
    if (configPending) return 'config_pending'
    if (!configured) return 'unconfigured'
    if (!hasTrustedBase) return 'no_trusted_base'
    if (uploadUnknown) return 'upload_unknown'
    if (relationClassification === 'diverged') return 'diverged'
    if (hasUnuploadedChanges === true) return 'local_unuploaded'
    if (checking) return 'checking'
    if (offline) return 'offline'
    if (uploading) return 'uploading'
    return 'relation_unknown'
  }

  const pendingOrUnknown = Boolean(
    packageVerifiedWaitingDescriptor ||
      descriptorPending ||
      relationPending ||
      restorePending ||
      configPending ||
      recoveryRequired,
  )
  const coveredValid =
    status === 'covered' &&
    configured &&
    hasTrustedBase &&
    scopeCode !== null &&
    revision !== 'rev-unavailable' &&
    checkId !== null &&
    hasSameGenerationEvidence &&
    checkCompleteSafe &&
    checkReasonCompatible &&
    relationReasonCompatible &&
    relationBranchCompatible &&
    riskFlagsClean &&
    (relationClassification === 'covered' ||
      relationClassification === 'local_changed') &&
    hasUnuploadedChanges === false &&
    !checking &&
    !pendingOrUnknown &&
    localChangeSeq !== null &&
    coveredChangeSeq !== null &&
    localChangeSeq === coveredChangeSeq &&
    raw.first_backup_required !== true
  const firstBackupValid =
    status === 'first_backup_required' &&
    configured &&
    consented &&
    emptyRootConfirmed &&
    hasTrustedBase &&
    scopeCode !== null &&
    revision !== 'rev-unavailable' &&
    checkId !== null &&
    !hasSameGenerationEvidence &&
    checkCompleteSafe &&
    checkReasonCompatible &&
    relationReasonCompatible &&
    relationBranchCompatible &&
    riskFlagsClean &&
    (relationClassification === 'covered' ||
      relationClassification === 'local_changed') &&
    hasUnuploadedChanges !== true &&
    !checking &&
    !pendingOrUnknown &&
    (raw.first_backup_required === undefined ||
      raw.first_backup_required === true)
  if (status === 'covered' && !coveredValid) status = fallbackStatus()
  if (status === 'first_backup_required' && !firstBackupValid) {
    status = fallbackStatus()
  }
  // A contradictory explicit first-backup flag alongside a covered claim is
  // never allowed to become either kind of success.
  if (raw.first_backup_required === true && status === 'covered') {
    status = fallbackStatus()
  }

  const firstBackupRequired = status === 'first_backup_required'
  const relationDetail =
    status === 'relation_unknown' || status === 'external_clue'
      ? relation?.reason && REASON_DETAILS[relation.reason]
        ? REASON_DETAILS[relation.reason]
        : MAIN_DETAILS[status]
      : MAIN_DETAILS[status]
  const mainText = MAIN_TEXTS[status]
  const mainDetail = relationDetail || MAIN_DETAILS.relation_unknown
  // Target-related times/check facts require a valid active target scope,
  // configuration and view revision; the independent local folder backup and
  // active-archive save time remain separate.
  const lastCheckAtVisible = attributableTarget ? checkAt : null
  const lastCheckCompletedAtVisible = attributableTarget
    ? checkCompletedAt
    : null
  const lastCheckStateVisible = attributableTarget ? checkState : 'not_started'
  const lastCheckResultVisible = attributableTarget ? checkResult : 'not_started'
  const lastFailureVisible = attributableTarget ? failure : null
  const localBackupVisible =
    status === 'maintenance_blocked' ||
    status === 'ledger_corrupt' ||
    status === 'ledger_unavailable' ||
    status === 'unavailable'
      ? null
      : formatWorkbenchTime(raw.last_local_backup_at)
  const trigger =
    parsedUploadAt !== null &&
    (raw.last_confirmed_upload_trigger === 'manual' ||
      raw.last_confirmed_upload_trigger === 'scheduled')
      ? raw.last_confirmed_upload_trigger
      : null
  const rawCheckReason = safeCode(raw.last_check_reason, 80)
  const checkReason =
    rawCheckReason && rawCheckReason in REASON_DETAILS ? rawCheckReason : null
  const normalizedRelation = relation
    ? {
        classification: relation.classification,
        reason:
          relation.reason in REASON_DETAILS ? relation.reason : 'UNKNOWN',
        branchCount: relation.branchCount,
      }
    : null
  const actions = normalizeActions(raw.actions)
  // Keep normalized historical evidence even when the status is a warning or
  // contradictory; malformed timestamps always stay blank.
  return {
    available: true,
    configured,
    consented,
    emptyRootConfirmed,
    hasTrustedBase,
    scopeCode,
    mainStatus: status,
    mainText,
    mainDetail,
    parallel: derivedParallel(
      {
        unsavedInput,
        hasUnuploadedChanges,
        uploading,
        uploadUnknown,
        offline,
        packageVerifiedWaitingDescriptor,
        relationClassification,
      },
      status,
    ),
    localChangeSeq,
    coveredChangeSeq,
    hasUnuploadedChanges,
    hasUnsavedInput: unsavedInput,
    uploadUnknown,
    uploading,
    packageVerifiedWaitingDescriptor,
    descriptorPending,
    relationPending,
    restorePending,
    configPending,
    offline,
    recoveryRequired,
    firstBackupRequired,
    lastConfirmedUploadAt: parsedUploadAt,
    lastConfirmedUploadTrigger: trigger,
    adoptedAt: parsedAdoptedAt,
    lastLocalBackupAt: localBackupVisible,
    lastPlanSuccessAt: attributableTarget
      ? formatWorkbenchTime(raw.last_plan_success_at)
      : null,
    lastLocalSaveAt: formatWorkbenchTime(raw.last_local_save_at),
    lastCheckAt: lastCheckAtVisible,
    lastCheckCompletedAt: lastCheckCompletedAtVisible,
    lastCheckState: lastCheckStateVisible,
    lastCheckResult: lastCheckResultVisible,
    lastCheckResultText: workbenchCheckResultText(
      lastCheckStateVisible,
      lastCheckResultVisible,
      attributableTarget ? checkReason : null,
    ),
    lastCheckReason: attributableTarget ? checkReason : null,
    lastFailure: lastFailureVisible,
    relation: normalizedRelation,
    checkId: attributableTarget ? checkId : null,
    firstBackupRequiredFlag: firstBackupRequired,
    viewRevision: revision,
    actions,
  }
}

export function workbenchActionErrorText(raw: unknown): string {
  if (!isRecord(raw) || !isRecord(raw.error)) {
    return ACTION_ERROR_TEXTS.WORKBENCH_ACTION_FAILED
  }
  const code = typeof raw.error.code === 'string' ? raw.error.code : ''
  return (
    ACTION_ERROR_TEXTS[code] ??
    ACTION_ERROR_TEXTS.WORKBENCH_ACTION_FAILED
  )
}

export function workbenchParallelTexts(
  view: BackupWorkbenchView | null,
): string[] {
  return view ? view.parallel.map((item) => item.text) : []
}

export function createBackupWorkbenchController(options: {
  host?: BackupWorkbenchHost | null
  onChange?: (state: BackupWorkbenchState) => void
  now?: () => number
} = {}) {
  const host = options.host ?? null
  const now = options.now ?? (() => Date.now())
  let state: BackupWorkbenchState = {
    view: null,
    loading: false,
    readFailed: false,
    busyAction: null,
    actionNotice: '',
    actionError: '',
    unsavedInput: false,
    pageReady: false,
  }
  let pageTicket = ''
  let pageGeneration = 0
  let pageEpoch = 0
  let statusEpoch = 0
  let refreshHeld = false
  let refreshInFlight: Promise<void> | null = null
  let refreshInFlightToken = 0
  let refreshTokenSeq = 0
  let queuedForceRefresh = false
  let actionSeq = 0
  let unsavedSeq = 0
  let unsavedDesired = false
  let unsavedLastSucceeded: boolean | null = null
  let unsavedFailedDesired: boolean | null = null
  let unsavedFailedAt = 0
  let unsavedRetryCount = 0
  let unsavedRunning = false

  const emit = () => {
    options.onChange?.({ ...state })
  }
  const setState = (patch: Partial<BackupWorkbenchState>) => {
    state = { ...state, ...patch }
    emit()
  }
  const getState = () => ({ ...state })

  const invalidateRefresh = () => {
    statusEpoch += 1
    refreshTokenSeq += 1
    refreshInFlight = null
    refreshInFlightToken = 0
    queuedForceRefresh = false
  }

  const resetUnsavedForPage = () => {
    unsavedSeq = 0
    unsavedLastSucceeded = null
    unsavedFailedDesired = null
    unsavedFailedAt = 0
    unsavedRetryCount = 0
    unsavedRunning = false
  }

  const setPage = (ticket: string, generation: number) => {
    const nextTicket = typeof ticket === 'string' ? ticket : ''
    const nextGen = Number.isSafeInteger(generation) ? generation : 0
    if (nextTicket === pageTicket && nextGen === pageGeneration) {
      return
    }
    pageEpoch += 1
    pageTicket = nextTicket
    pageGeneration = nextGen
    invalidateRefresh()
    refreshHeld = false
    actionSeq += 1
    resetUnsavedForPage()
    setState({
      view: null,
      loading: false,
      readFailed: false,
      busyAction: null,
      actionNotice: '',
      actionError: '',
      pageReady: Boolean(nextTicket),
      unsavedInput: unsavedDesired,
    })
    if (nextTicket) pushUnsaved()
  }

  const clearPage = () => {
    pageEpoch += 1
    pageTicket = ''
    pageGeneration = 0
    invalidateRefresh()
    refreshHeld = false
    actionSeq += 1
    resetUnsavedForPage()
    setState({
      view: null,
      loading: false,
      readFailed: false,
      busyAction: null,
      actionNotice: '',
      actionError: '',
      pageReady: false,
    })
  }

  const holdRefresh = (held: boolean) => {
    refreshHeld = held === true
  }

  const refresh = async (opts: { force?: boolean } = {}): Promise<void> => {
    if (!host || !pageTicket) return
    if ((refreshHeld || state.busyAction !== null) && opts.force !== true) {
      return
    }
    if (refreshInFlight) {
      if (opts.force === true) queuedForceRefresh = true
      return refreshInFlight
    }
    const epoch = pageEpoch
    const snapshotStatusEpoch = statusEpoch
    const token = ++refreshTokenSeq
    refreshInFlightToken = token
    setState({ loading: true })
    const run = (async () => {
      try {
        const raw = await host.getBackupWorkbenchStatus()
        if (
          epoch !== pageEpoch ||
          snapshotStatusEpoch !== statusEpoch ||
          refreshInFlightToken !== token
        ) {
          return
        }
        const next = normalizeBackupWorkbenchStatus(raw)
        const previousScope = state.view?.scopeCode ?? null
        const nextScope = next.scopeCode
        const scopeChanged =
          previousScope !== null &&
          nextScope !== null &&
          previousScope !== nextScope
        const nextChecking =
          next.lastCheckState === 'checking' ||
          next.lastCheckState === 'pending' ||
          next.lastCheckState === 'retry_wait'
        const transientProgressCleared =
          !nextChecking &&
          (state.actionNotice === CHECK_STARTED_NOTICE ||
            state.actionNotice === EMPTY_ROOT_CHECK_NOTICE)
        setState({
          view: next,
          loading: false,
          readFailed: !next.available,
          actionNotice:
            scopeChanged || transientProgressCleared ? '' : state.actionNotice,
          actionError: scopeChanged ? '' : state.actionError,
        })
      } catch {
        if (
          epoch !== pageEpoch ||
          snapshotStatusEpoch !== statusEpoch ||
          refreshInFlightToken !== token
        ) {
          return
        }
        setState({
          view: unavailableWorkbenchView('read_failed'),
          loading: false,
          readFailed: true,
          actionNotice: '',
          actionError: '',
        })
      }
    })()
    refreshInFlight = run
    try {
      await run
    } finally {
      if (refreshInFlightToken === token) {
        refreshInFlight = null
        refreshInFlightToken = 0
        const shouldForce = queuedForceRefresh
        queuedForceRefresh = false
        if (
          shouldForce &&
          epoch === pageEpoch &&
          snapshotStatusEpoch === statusEpoch &&
          !refreshHeld &&
          state.busyAction === null
        ) {
          void refresh({ force: true })
        }
      }
    }
  }

  interface ActionToken {
    token: number
    epoch: number
    status: number
  }

  const beginAction = (
    action: 'check' | 'consent' | 'empty' | 'verify' | 'continue',
  ): ActionToken | null => {
    if (state.busyAction !== null) return null
    const token = ++actionSeq
    setState({ busyAction: action, actionNotice: '', actionError: '' })
    return { token, epoch: pageEpoch, status: statusEpoch }
  }

  const actionValid = (value: ActionToken) =>
    value.epoch === pageEpoch &&
    value.status === statusEpoch &&
    value.token === actionSeq

  const finishAction = (
    value: ActionToken,
    patch: Partial<BackupWorkbenchState>,
  ) => {
    if (!actionValid(value)) return false
    setState({ busyAction: null, ...patch })
    return true
  }

  const startCheck = async () => {
    if (
      !host ||
      !pageTicket ||
      !state.view?.actions.manualCheck.available
    ) {
      setState({ actionError: '当前状态不能开始检查，请刷新状态后再试。' })
      return
    }
    if (
      state.view?.lastCheckState === 'checking' ||
      state.view?.lastCheckState === 'pending' ||
      state.view?.lastCheckState === 'retry_wait'
    ) {
      setState({ actionError: '正在检查远端备份，请稍候。' })
      return
    }
    const action = beginAction('check')
    if (!action) return
    try {
      const raw = await host.startBackupWorkbenchCheck()
      if (!actionValid(action)) return
      if (isRecord(raw) && raw.ok === true) {
        if (
          !finishAction(action, {
            actionNotice: CHECK_STARTED_NOTICE,
          })
        ) {
          return
        }
        if (actionValid(action)) await refresh({ force: true })
      } else {
        finishAction(action, { actionError: workbenchActionErrorText(raw) })
      }
    } catch {
      if (actionValid(action)) {
        finishAction(action, { actionError: workbenchActionErrorText(null) })
      }
    }
  }

  const confirmConsent = async (binding: string) => {
    const offered = state.view?.actions.targetConsent
    if (
      !host ||
      !pageTicket ||
      !offered?.available ||
      offered.binding === null ||
      offered.binding !== binding
    ) {
      setState({
        actionError:
          offered?.available === true && typeof binding === 'string'
            ? '确认已失效，请关闭后刷新状态再重试。'
            : '当前不能确认目标许可，请刷新状态后再试。',
      })
      return
    }
    if (typeof binding !== 'string' || !TOKEN.test(binding)) {
      setState({ actionError: '确认已失效，请关闭后刷新状态再重试。' })
      return
    }
    const action = beginAction('consent')
    if (!action) return
    try {
      const raw = await host.confirmBackupWorkbenchTargetConsent({
        confirmed: true,
        binding,
      })
      if (!actionValid(action)) return
      if (isRecord(raw) && raw.ok === true) {
        if (!finishAction(action, { actionNotice: '已记录当前目标许可。' })) {
          return
        }
        if (actionValid(action)) await refresh({ force: true })
      } else {
        finishAction(action, { actionError: workbenchActionErrorText(raw) })
      }
    } catch {
      if (actionValid(action)) {
        finishAction(action, { actionError: workbenchActionErrorText(null) })
      }
    }
  }

  const confirmEmptyRoot = async (binding: string) => {
    const offered = state.view?.actions.emptyTargetRoot
    if (
      !host ||
      !pageTicket ||
      !offered?.available ||
      offered.binding === null ||
      offered.binding !== binding
    ) {
      setState({
        actionError:
          offered?.available === true && typeof binding === 'string'
            ? '确认已失效，请关闭后刷新状态再重试。'
            : '当前不能确认空目录起点，请刷新状态后再试。',
      })
      return
    }
    if (typeof binding !== 'string' || !TOKEN.test(binding)) {
      setState({ actionError: '确认已失效，请关闭后刷新状态再重试。' })
      return
    }
    const action = beginAction('empty')
    if (!action) return
    try {
      const raw = await host.confirmBackupWorkbenchEmptyTargetRoot({
        confirmed: true,
        binding,
      })
      if (!actionValid(action)) return
      if (isRecord(raw) && raw.ok === true) {
        if (
          !finishAction(action, {
            actionNotice: EMPTY_ROOT_CHECK_NOTICE,
          })
        ) {
          return
        }
        if (actionValid(action)) await refresh({ force: true })
      } else {
        finishAction(action, { actionError: workbenchActionErrorText(raw) })
      }
    } catch {
      if (actionValid(action)) {
        finishAction(action, { actionError: workbenchActionErrorText(null) })
      }
    }
  }

  interface ContinuationResult {
    ok: boolean
    ref?: { requestId: string; operationId: string; generation: number }
  }

  const verifyRemote = async (
    binding: string,
    password?: string | null,
  ): Promise<{
    ok: boolean
    verified?: boolean
    state?: string
    passwordRequired?: boolean
  }> => {
    const offered = state.view?.actions.verifyRemote
    if (
      !host ||
      !pageTicket ||
      state.view?.mainStatus !== 'external_clue' ||
      offered?.available !== true ||
      offered.binding === null ||
      offered.binding !== binding ||
      typeof binding !== 'string' ||
      !TOKEN.test(binding)
    ) {
      setState({
        actionError:
          offered?.available === true && typeof binding === 'string'
            ? '确认已失效，请刷新状态后再核对。'
            : '当前状态不能核对远端来源，请刷新状态后再试。',
      })
      return { ok: false }
    }
    if (typeof host.verifyBackupWorkbenchRemote !== 'function') {
      setState({ actionError: ACTION_ERROR_TEXTS.WORKBENCH_SHORTCUT_UNAVAILABLE })
      return { ok: false }
    }
    const secret =
      typeof password === 'string' && password.length > 0 ? password : undefined
    const action = beginAction('verify')
    if (!action) return { ok: false }
    try {
      const raw = await host.verifyBackupWorkbenchRemote({
        binding,
        ...(secret === undefined ? {} : { password: secret }),
      })
      if (!actionValid(action)) return { ok: false }
      if (!isRecord(raw) || raw.ok !== true || isRecord(raw.error)) {
        finishAction(action, { actionError: workbenchActionErrorText(raw) })
        return { ok: false }
      }
      const allowedStates = new Set([
        'successor',
        'reviewed',
        'password_required',
        'pending',
      ])
      const nextState =
        typeof raw.state === 'string' && allowedStates.has(raw.state)
          ? raw.state
          : 'pending'
      const verified = raw.verified === true
      const passwordRequired =
        raw.password_required === true || nextState === 'password_required'
      const notice = passwordRequired
        ? '远端备份已加密，请输入创建备份时使用的密码后再核对。'
        : verified && nextState === 'successor'
          ? '来源已核实，可点击“接续工作”。'
          : verified
            ? '来源已核实，请按当前状态提示继续。'
            : '来源尚未核实完成，请稍后重新检查。'
      if (!finishAction(action, { actionNotice: notice })) {
        return { ok: false }
      }
      if (actionValid(action)) await refresh({ force: true })
      return {
        ok: true,
        verified,
        state: nextState,
        passwordRequired,
      }
    } catch {
      if (actionValid(action)) {
        finishAction(action, { actionError: workbenchActionErrorText(null) })
      }
      return { ok: false }
    }
  }

  const continueWork = async (binding: string): Promise<ContinuationResult> => {
    const offered = state.view?.actions.continueWork
    if (
      !host ||
      !pageTicket ||
      state.view?.mainStatus !== 'remote_successor' ||
      offered?.available !== true ||
      offered.binding === null ||
      offered.binding !== binding ||
      typeof binding !== 'string' ||
      !TOKEN.test(binding)
    ) {
      setState({
        actionError:
          offered?.available === true && typeof binding === 'string'
            ? '确认已失效，请刷新状态后再接续。'
            : '当前状态不能直接接续，请刷新状态后再试。',
      })
      return { ok: false }
    }
    if (state.unsavedInput || state.view?.hasUnsavedInput === true) {
      setState({
        actionError: '还有输入未保存，请先保存或处理后再接续。',
      })
      return { ok: false }
    }
    if (typeof host.startBackupWorkbenchContinuation !== 'function') {
      setState({ actionError: ACTION_ERROR_TEXTS.WORKBENCH_SHORTCUT_UNAVAILABLE })
      return { ok: false }
    }
    const action = beginAction('continue')
    if (!action) return { ok: false }
    try {
      const raw = await host.startBackupWorkbenchContinuation({ binding })
      if (!actionValid(action)) return { ok: false }
      if (!isRecord(raw) || raw.ok !== true || isRecord(raw.error)) {
        finishAction(action, { actionError: workbenchActionErrorText(raw) })
        return { ok: false }
      }
      let ref: ContinuationResult['ref']
      if (isRecord(raw.ref)) {
        const rawRef = raw.ref as Record<string, unknown>
        if (
          typeof rawRef.requestId === 'string' &&
          rawRef.requestId &&
          typeof rawRef.operationId === 'string' &&
          rawRef.operationId &&
          typeof rawRef.generation === 'number' &&
          Number.isSafeInteger(rawRef.generation) &&
          rawRef.generation > 0
        ) {
          ref = {
            requestId: rawRef.requestId,
            operationId: rawRef.operationId,
            generation: rawRef.generation,
          }
        }
      }
      if (!ref) {
        finishAction(action, { actionError: workbenchActionErrorText(null) })
        return { ok: false }
      }
      if (
        !finishAction(action, {
          actionNotice: '已开始接续下载，请在恢复面板核对下载进度与预览。',
        })
      ) {
        return { ok: false }
      }
      if (actionValid(action)) await refresh({ force: true })
      return { ok: true, ref }
    } catch {
      if (actionValid(action)) {
        finishAction(action, { actionError: workbenchActionErrorText(null) })
      }
      return { ok: false }
    }
  }

  function unsavedBackoffMs(): number {
    const exp = Math.max(0, Math.min(unsavedRetryCount - 1, 8))
    return Math.min(
      WORKBENCH_UNSAVED_BACKOFF_MAX_MS,
      WORKBENCH_UNSAVED_BACKOFF_BASE_MS * 2 ** exp,
    )
  }

  const unsavedFailedDue = (): boolean => {
    if (unsavedFailedDesired !== unsavedDesired) return true
    return now() - unsavedFailedAt >= unsavedBackoffMs()
  }

  const pushUnsaved = (): void => {
    if (!host || !pageTicket || unsavedRunning) return
    if (unsavedDesired === unsavedLastSucceeded) return
    if (!unsavedFailedDue()) return
    unsavedRunning = true
    const epoch = pageEpoch
    const seq = ++unsavedSeq
    const desired = unsavedDesired
    const ticket = pageTicket
    const finishAttempt = () => {
      unsavedRunning = false
      if (unsavedDesired !== desired) {
        if (unsavedDesired !== unsavedLastSucceeded) {
          unsavedFailedDesired = null
          unsavedFailedAt = 0
          unsavedRetryCount = 0
          pushUnsaved()
        }
      }
    }
    void (async () => {
      let accepted = false
      try {
        const raw = await host.setBackupWorkbenchUnsavedInput({
          seq,
          unsavedInput: desired,
          pageTicket: ticket,
        })
        if (epoch !== pageEpoch) return
        accepted = isRecord(raw) && raw.ok === true
      } catch {
        if (epoch !== pageEpoch) return
        accepted = false
      }
      if (epoch !== pageEpoch) return
      if (accepted) {
        unsavedLastSucceeded = desired
        if (unsavedFailedDesired === desired) {
          unsavedFailedDesired = null
          unsavedFailedAt = 0
          unsavedRetryCount = 0
        }
      } else if (desired !== unsavedLastSucceeded) {
        unsavedFailedDesired = desired
        unsavedFailedAt = now()
        unsavedRetryCount = Math.min(unsavedRetryCount + 1, 8)
      }
      finishAttempt()
    })()
  }

  const setUnsavedInput = (present: boolean) => {
    const value = present === true
    const previous = unsavedDesired
    unsavedDesired = value
    if (state.unsavedInput !== value) setState({ unsavedInput: value })
    if (value !== previous) {
      // A real state change always gets a fresh attempt; failure memory is
      // cleared so returning to an earlier value cannot wedge synchronization.
      unsavedFailedDesired = null
      unsavedFailedAt = 0
      unsavedRetryCount = 0
    }
    pushUnsaved()
  }

  const clearActionMessages = () => {
    if (state.actionNotice || state.actionError) {
      setState({ actionNotice: '', actionError: '' })
    }
  }

  const clearStatus = () => {
    invalidateRefresh()
    refreshHeld = false
    actionSeq += 1
    setState({
      view: null,
      loading: false,
      readFailed: false,
      busyAction: null,
      actionNotice: '',
      actionError: '',
    })
  }

  return {
    getState,
    setPage,
    clearPage,
    clearStatus,
    holdRefresh,
    refresh,
    startCheck,
    confirmConsent,
    confirmEmptyRoot,
    verifyRemote,
    continueWork,
    setUnsavedInput,
    clearActionMessages,
  }
}

export type BackupWorkbenchController = ReturnType<
  typeof createBackupWorkbenchController
>
