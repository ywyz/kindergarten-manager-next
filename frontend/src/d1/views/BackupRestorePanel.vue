<script setup lang="ts">
/**
 * B2 backup/restore panel.
 *
 * The panel owns presentation and the local confirmation/password state only.
 * Native file selection, file handles, page ticket/session, operation
 * idempotency and the actual backup/restore work are supplied by the host
 * adapter.  No path, PID, command, URL or base64 payload is handled here.
 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import BackupWorkbenchStatus from '../components/BackupWorkbenchStatus.vue'
import type { BackupWorkbenchView } from '../backupWorkbench'
import {
  BACKUP_UNSAVED_INPUT_NOTICE,
  canCancelPhase,
  canClosePhase,
  describeBackupContinuity,
  errorText,
  formatBackupDisplayDate,
  isActivePhase,
  isPhaseRegression,
  isTerminalPhase,
  newRequestId,
  normalizeBackupContinuityStatus,
  operationRefOf,
  phaseText,
  progressLabel,
  progressPercent,
  REOPEN_FAILED_DESCRIPTION,
  REOPEN_FAILED_MESSAGE,
  RESTORE_PENDING_DESCRIPTION,
  RESTORE_RECOVERED_PENDING_TITLE,
  isRestorePendingCode,
  resolveBackupContinuityHost,
  resolveBackupScheduleHost,
  resolveWebdavHost,
  statusMatchesRef,
  type BackupContinuityView,
  type BackupRestoreHost,
  type BackupScheduleHost,
  type BackupScheduleView,
  type BackupTargetSelection,
  type MaintenanceCompletion,
  type MaintenanceErrorView,
  type MaintenanceKind,
  type MaintenanceOperationRef,
  type MaintenancePhase,
  type MaintenanceProgress,
  type MaintenanceStatus,
  type RestorePreviewView,
  type RestoreSelection,
  type WebdavConfigView,
  type WebdavVersionView,
  webdavErrorText,
} from '../backupMaintenance'

const props = withDefaults(
  defineProps<{
    open: boolean
    mode: 'setup' | 'settings'
    host: BackupRestoreHost
    frozen?: boolean
    /**
     * When true the panel is rendered inside another page (e.g. Settings) and
     * must not draw its own dialog chrome/backdrop; layout and page placement
     * stay with the embedding view.  This is purely presentational — no
     * behavior or host contract changes.
     */
    embedded?: boolean
    /**
     * Settings embeds one operation area at a time so backup and restore are
     * separate, explicit tabs.  The standalone setup dialog keeps ``all`` and
     * therefore both restore sources.  An active operation always remains
     * visible outside these sections, so progress is never hidden by
     * switching.
     */
    view?:
      | 'all'
      | 'webdav-backup'
      | 'local-backup'
      | 'local-restore'
      | 'webdav-restore'
      | 'schedule'
    /** WD4 shared status view supplied by App (single controller instance). */
    showWorkbenchStatus?: boolean
    workbenchView?: BackupWorkbenchView | null
    workbenchLoading?: boolean
    workbenchReadFailed?: boolean
    workbenchUnsavedInput?: boolean
    workbenchBusyAction?:
      | 'check'
      | 'consent'
      | 'empty'
      | 'verify'
      | 'continue'
      | null
    workbenchNotice?: string
    workbenchError?: string
    /** One already-started continuation download operation from the workbench. */
    initialOperationRef?: MaintenanceOperationRef | null
    /** Display-safe current archive summary for the replacement preview. */
    currentArchiveLabel?: string
  }>(),
  { view: 'all', showWorkbenchStatus: false },
)

const emit = defineEmits<{
  (e: 'update:open', value: boolean): void
  (e: 'busy', value: boolean): void
  (e: 'blocking', value: boolean): void
  (e: 'completed', value: MaintenanceCompletion): void
  (e: 'recovered', pending: boolean, operationKey?: string): void
  (e: 'recovery-blocked', pending: boolean, code: string, operationKey?: string): void
  (e: 'workbench-refresh'): void
  (e: 'workbench-invalidated'): void
  (e: 'workbench-check'): void
  (e: 'workbench-consent', binding: string): void
  (e: 'workbench-empty-root', binding: string): void
  (e: 'workbench-verify-remote', binding: string, password: string | null): void
  (e: 'workbench-continue-work', binding: string): void
  (e: 'workbench-open-settings'): void
  (e: 'workbench-hold-refresh', held: boolean): void
  (e: 'continuation-consumed'): void
}>()

const POLL_MS = 350

const webdav = resolveWebdavHost(props.host)
const scheduleHost: BackupScheduleHost | null = resolveBackupScheduleHost(props.host)
const continuityHost = resolveBackupContinuityHost(props.host)

let disposed = false
let epoch = 0
let pollTimer: ReturnType<typeof setTimeout> | null = null
let polling = false
let cancelInFlight: Promise<void> | null = null
let continuityEpoch = 0

const phase = ref<MaintenancePhase>('idle')
const kind = ref<MaintenanceKind>('backup')
const startupDetail = ref('')
const progress = ref<MaintenanceProgress | undefined>()
const preview = ref<RestorePreviewView | null>(null)
const protection = ref<{ displayText: string } | null>(null)
const error = ref<MaintenanceErrorView | null>(null)
const backupTarget = ref<BackupTargetSelection | null>(null)
const selection = ref<RestoreSelection | null>(null)
const password = ref('')
const passwordChoice = ref<'password' | 'plaintext' | null>(null)
const plaintextAcknowledged = ref(false)
const confirmChecked = ref(false)
const operation = ref<MaintenanceOperationRef | null>(null)
const pendingRequestId = ref('')
const startUnconfirmed = ref(false)
const cancelRequested = ref(false)
const continuationActive = ref(false)
const restoreOutcome = ref<
  'none' | 'restored' | 'restored_pending' | 'reopen_failed' | 'failed'
>('none')
let consumedInitialOperationKey = ''

// WebDAV (remote backup / cross-machine restore).  The endpoint password is
// only ever held in these local input refs until the host stores it with
// machine-local DPAPI protection; it is never part of a DTO or log.
const webdavAvailable = ref(true)
const webdavConfig = ref<WebdavConfigView | null>(null)
const webdavView = ref<'none' | 'config' | 'versions'>('none')
const webdavLoading = ref(false)
const webdavError = ref('')
const webdavNotice = ref('')
const webdavUrl = ref('')
const webdavUsername = ref('')
const webdavPassword = ref('')
const webdavVersions = ref<WebdavVersionView[]>([])
const webdavFingerprint = ref('')
const webdavSelected = ref<WebdavVersionView | null>(null)
const webdavSelectionId = ref('')
/** Clear hint shown when the downloaded remote package is not encrypted. */
const webdavPlaintextNotice = ref('')
const backupTargetKind = ref<'local' | 'webdav'>('local')
const webdavBackupChoiceOpen = ref(false)
/**
 * Opt-in: carry the AI configuration and provider key inside this encrypted
 * backup so another machine can use them.  Defaults off; only meaningful for a
 * password-encrypted package (a plaintext package can never carry the key).
 */
const includeAiConfig = ref(false)

// Automatic backup schedule (settings only).  The bridge/host owns the folder
// id, DPAPI-protected password and native timer; the panel never sees a path.
const schedule = ref<BackupScheduleView | null>(null)
const scheduleAvailable = computed(() => scheduleHost !== null)
/**
 * An older plan may still target Nextcloud.  Its destination, frequency and
 * credentials are preserved; the page only offers an explicit switch to local
 * or WebDAV and never silently rewrites the record.
 */
const scheduleLegacyNextcloud = computed(
  () => schedule.value?.destination === 'nextcloud',
)
const scheduleLoading = ref(false)
const scheduleSaving = ref(false)
const scheduleError = ref('')
const scheduleNotice = ref('')
const scheduleEnabled = ref(false)
const scheduleDestination = ref<
  'local' | 'webdav' | 'nextcloud' | ''
>('local')
const scheduleTime = ref('02:00')
const scheduleIntervalHours = ref(24)
const scheduleFolderId = ref('')
const scheduleFolderDisplay = ref('')
const scheduleEncrypted = ref(true)
const scheduleIncludeAiConfig = ref(false)
const schedulePassword = ref('')
const schedulePlaintextAck = ref(false)
const scheduleTouched = ref(false)
/** Honest completion notice (e.g. a legacy package without the AI key). */
const completionWarning = ref('')

// WD1 read-only backup continuity state. Display only the 05 safe bridge DTO;
// no device/archive/target identifiers, accounts, paths or raw errors.
const continuityStatus = ref<BackupContinuityView | null>(null)
const continuityLoading = ref(false)
const continuityReadFailed = ref(false)
const continuityPresentation = computed(() =>
  continuityStatus.value
    ? describeBackupContinuity(continuityStatus.value, {
        readFailed: continuityReadFailed.value,
      })
    : null,
)
const continuityUnsavedNotice = BACKUP_UNSAVED_INPUT_NOTICE
const workbenchLocalNotice = ref('')
const workbenchLocalError = ref('')
const pendingWorkbenchConfig = ref(false)
const workbenchActionNotice = computed(
  () => workbenchLocalNotice.value || props.workbenchNotice || '',
)
const workbenchActionError = computed(
  () => workbenchLocalError.value || props.workbenchError || '',
)
const workbenchPanelLockReason = computed(() => {
  if (phase.value !== 'idle') {
    return '当前备份或恢复操作进行中，完成或取消后再操作。'
  }
  if (webdavLoading.value) return '正在读取或保存 WebDAV 配置，请稍候。'
  if (props.frozen) return '当前页面已冻结，暂不可操作。'
  return ''
})

const webdavConfigured = computed(
  () =>
    webdavAvailable.value &&
    webdavConfig.value?.configured === true &&
    webdavConfig.value?.passwordAvailable === true,
)
const webdavPasswordUnavailable = computed(
  () =>
    webdavConfig.value?.configured === true &&
    webdavConfig.value?.passwordAvailable === false,
)

// Settings shows one explicit operation tab at a time: backup to WebDAV,
// backup to local, restore from local, restore from WebDAV and the retained
// automatic schedule.  ``all`` keeps the standalone setup/recovery dialog.
const currentView = computed(() => props.view ?? 'all')
const showLocalBackupSection = computed(
  () => currentView.value === 'all' || currentView.value === 'local-backup',
)
const showLocalRestoreSection = computed(
  () => currentView.value === 'all' || currentView.value === 'local-restore',
)
const showWebdavBackupSection = computed(
  () => currentView.value === 'all' || currentView.value === 'webdav-backup',
)
const showWebdavRestoreSection = computed(
  () => currentView.value === 'all' || currentView.value === 'webdav-restore',
)
const showWebdavSection = computed(
  () => showWebdavBackupSection.value || showWebdavRestoreSection.value,
)
const showTransferSection = computed(() => currentView.value !== 'schedule')
const showScheduleSection = computed(
  () => currentView.value === 'all' || currentView.value === 'schedule',
)

const busy = computed(
  () =>
    props.open &&
    (pendingRequestId.value !== '' || isActivePhase(phase.value)),
)
const blocking = computed(() => {
  if (!props.open) return false
  // An embedded panel stays mounted while idle on the Settings page.  Idle is
  // not an active maintenance operation and must not lock shell navigation
  // (Settings → AI settings → prompts etc.).  The standalone dialog keeps the
  // old behavior because merely having that modal open is already a shell
  // interaction that must finish before leaving.
  if (pendingRequestId.value !== '') return true
  if (phase.value === 'idle') return !props.embedded
  return !isTerminalPhase(phase.value)
})
const canStartBackup = computed(
  () =>
    props.mode === 'settings' &&
    showLocalBackupSection.value &&
    phase.value === 'idle' &&
    !props.frozen,
)
const canStartRestore = computed(
  () =>
    showLocalRestoreSection.value &&
    phase.value === 'idle' &&
    !props.frozen,
)
const canCancel = computed(
  () => props.open && !props.frozen && canCancelPhase(phase.value),
)
const cancelButtonDisabled = computed(
  () =>
    props.frozen ||
    !canCancel.value ||
    phase.value === 'switching' ||
    phase.value === 'reopening',
)
const canClose = computed(
  () =>
    props.open &&
    !props.frozen &&
    canClosePhase(phase.value) &&
    pendingRequestId.value === '',
)
const previewUnsavedBlocked = computed(() => props.workbenchUnsavedInput === true)
const canConfirmPreview = computed(
  () =>
    phase.value === 'preview' &&
    preview.value !== null &&
    confirmChecked.value &&
    operation.value !== null &&
    !props.frozen &&
    !previewUnsavedBlocked.value,
)
const canSubmitCredentials = computed(() => {
  if (props.frozen) return false
  if (kind.value === 'backup') {
    if (passwordChoice.value === null) return false
    if (passwordChoice.value === 'password') return password.value.length > 0
    return plaintextAcknowledged.value
  }
  if (kind.value === 'restore') {
    return !selection.value?.encrypted || password.value.length > 0
  }
  return false
})
const passwordRequired = computed(() =>
  kind.value === 'restore'
    ? selection.value?.encrypted === true
    : passwordChoice.value === 'password',
)
const canStartWebdavBackup = computed(
  () =>
    props.mode === 'settings' &&
    showWebdavBackupSection.value &&
    phase.value === 'idle' &&
    webdavConfigured.value &&
    !props.frozen &&
    webdavView.value === 'none',
)
const canOpenWebdavVersions = computed(
  () =>
    showWebdavRestoreSection.value &&
    phase.value === 'idle' &&
    webdavConfigured.value &&
    !props.frozen,
)
const progressPercentValue = computed(() => progressPercent(progress.value))
const progressText = computed(() => progressLabel(progress.value))
const errorTextValue = computed(() => errorText(error.value ?? undefined))

/**
 * The error detail line must never repeat a claim the host message already
 * makes (most host failures already end with 「当前档案未更改」), and it must
 * never assert a definite outcome while the real state is still pending the
 * restart check (RESTORE_RESTART_REQUIRED / RECOVERY_REQUIRED / STATE_UNKNOWN
 * mean the transport stopped mid-flight: the archive may or may not have been
 * replaced).
 */
const ERROR_UNCHANGED_PHRASE = '当前档案未更改'
const ERROR_COMMITTED_PHRASE = '当前档案已被替换'
const ERROR_OUTCOME_UNKNOWN_CODES: ReadonlySet<string> = new Set([
  'RESTORE_RESTART_REQUIRED',
  'RESTORE_RECOVERY_REQUIRED',
  'RESTORE_STATE_UNKNOWN',
])
const ERROR_OUTCOME_UNKNOWN_DESCRIPTION =
  '本次结果需重启应用后核对：当前档案可能已替换也可能未更改，请按提示处理后再查看。'

const errorDescriptionValue = computed(() => {
  const current = error.value
  if (!current) return ''
  const message = current.message || ''
  if (isRestorePendingCode(current.code)) {
    return RESTORE_PENDING_DESCRIPTION
  }
  if (current.code === 'REOPEN_FAILED') {
    return REOPEN_FAILED_DESCRIPTION
  }
  if (ERROR_OUTCOME_UNKNOWN_CODES.has(current.code)) {
    return ERROR_OUTCOME_UNKNOWN_DESCRIPTION
  }
  if (current.committed) {
    if (message.includes(ERROR_COMMITTED_PHRASE)) return ''
    return '当前档案已被替换；请按提示重启或联系维护者。'
  }
  if (kind.value !== 'restore') return ''
  if (message.includes(ERROR_UNCHANGED_PHRASE)) return ''
  return '当前档案未更改。'
})
const title = computed(() => {
  // The shared panel is also the first-setup entry; there it must not claim
  // that only a local file can be used.
  if (phase.value === 'idle') {
    if (kind.value !== 'restore') return '备份与恢复'
    if (currentView.value === 'webdav-restore') return '从 WebDAV 恢复'
    if (currentView.value === 'local-restore') return '从本地备份恢复'
    return '从备份恢复'
  }
  return phaseText(phase.value, kind.value)
})
const operationLabel = computed(() => {
  if (kind.value === 'backup') return '完整备份'
  if (continuationActive.value) return '接续工作'
  return webdavSelectionId.value || currentView.value === 'webdav-restore'
    ? '从 WebDAV 恢复'
    : '从本地备份恢复'
})
const credentialLabel = computed(() => {
  // An opted-in portable package is re-sealed onto this machine after the
  // switch, so it must not be presented as needing re-entry in the preview.
  if (preview.value?.credentialPortable) {
    return '备份包含 AI 密钥，恢复后将写入本机；请在完成后确认'
  }
  switch (preview.value?.credentialAvailability) {
    case 'available':
      return '同机加密凭据仍可用'
    case 'needs_reentry':
      return 'AI 凭据需重新填写'
    default:
      return 'AI 凭据可用性待核对（不代表本机未配置）'
  }
})

function countLabel(value: unknown): string {
  return typeof value === 'number' &&
    Number.isFinite(value) &&
    value >= 0 &&
    Number.isSafeInteger(value)
    ? String(value)
    : '待核对'
}

function previewCountString(key: keyof RestorePreviewView['counts']): string {
  return countLabel(preview.value?.counts?.[key])
}

const previewPhotoTotal = computed<number | null>(() => {
  const photos = preview.value?.counts?.photos
  const listening = preview.value?.counts?.listeningPhotos
  if (
    typeof photos === 'number' &&
    Number.isFinite(photos) &&
    photos >= 0 &&
    typeof listening === 'number' &&
    Number.isFinite(listening) &&
    listening >= 0
  ) {
    return photos + listening
  }
  return null
})
const previewSourceText = computed(() => {
  if (continuationActive.value) {
    return '来源：可信唯一后继（另一台电脑的 WebDAV 备份）'
  }
  if (webdavSelectionId.value || currentView.value === 'webdav-restore') {
    return '来源：WebDAV 远端备份'
  }
  return '来源：本机备份文件'
})
const previewDisplayCreatedAt = computed(
  () =>
    formatBackupDisplayDate(preview.value?.createdAt) ||
    '待核对',
)
const previewScopeText = computed(() => {
  const current = preview.value
  if (!current) return '待核对'
  const profile =
    current.profileLabel ||
    (current.profilePresent === false
      ? '空档（备份不含档案资料）'
      : '待核对')
  return `档案：${profile} · 班级：${current.classLabel || '待核对'} · 学期：${current.termLabel || '待核对'}`
})
const previewDiffText = computed(() => '新旧差异：逐项差异待核对。')
const PREVIEW_WARNING_TEXTS: Readonly<Record<string, string>> = {
  legacy_schema_migrated: '旧版备份格式将升级，恢复后请核对资料。',
  empty_profile: '该备份为空档，不包含档案资料。',
  credential_unavailable:
    '备份配置了 AI 凭据，但本机无法解开；恢复后需要重新填写。',
  ai_key_needs_password:
    '备份含 AI 密钥，但本次没有可用密码，未恢复密钥；恢复后需要重新填写。',
}
const previewWarningLines = computed(() => {
  const warnings = preview.value?.warnings ?? []
  const lines: string[] = []
  for (const item of warnings) {
    const text = PREVIEW_WARNING_TEXTS[item]
    if (text && !lines.includes(text)) lines.push(text)
    if (lines.length >= 6) break
  }
  return lines
})
const previewClassroomText = computed(() => {
  const note = '班务说明：此版本暂未接入班务，旧包不含班务资料。'
  if (preview.value?.profilePresent === false) {
    return `${note}该备份为空档，不包含档案资料。`
  }
  return note
})
const currentArchiveText = computed(() => {
  const label =
    typeof props.currentArchiveLabel === 'string'
      ? props.currentArchiveLabel.trim()
      : ''
  if (label) return label
  const saved = props.workbenchView?.lastLocalSaveAt
  if (saved) return `本机当前档案（最近保存 ${saved}）`
  return '本机当前档案（名称待核对）'
})
const confirmButtonText = computed(() => '确认恢复这份备份')
const confirmBoundaryText = computed(
  () =>
    '确认后将先为当前整组档案创建并核验恢复前完整保护副本，再整组替换并重新打开。保护副本自动保留、不会自动删除；进入切换或重开后不能取消，也不会自动上传备份。',
)
const restoreCompletionTitle = computed(() => {
  if (kind.value !== 'restore') return '备份操作已结束'
  if (restoreOutcome.value === 'restored_pending') return '已恢复，接续状态待核对'
  if (restoreOutcome.value === 'reopen_failed') {
    return REOPEN_FAILED_MESSAGE
  }
  return '已从所选版本恢复'
})
const restoreCompletionSubtitle = computed(() => {
  if (kind.value !== 'restore') {
    return '本次备份操作已结束；是否已确认覆盖请以当前备份状态为准。'
  }
  if (restoreOutcome.value === 'restored_pending') {
    return '资料已恢复并重新打开，但接续基准或账本尚未确认；请重新打开工作台核对当前备份状态，不会自动重装或上传。'
  }
  return '资料已从所选版本恢复并重新打开；不会自动上传备份，请在当前档案中核对后继续。'
})
const switchBoundaryText = computed(() => {
  if (phase.value === 'waiting' || phase.value === 'protection') {
    return '当前档案尚未替换；即将进行整组保护和切换。进入切换后不能取消，也不会自动上传备份。'
  }
  if (phase.value === 'switching' || phase.value === 'reopening') {
    return '已进入整组替换/重开边界，不能取消；请保持应用打开，不要重复操作或关闭窗口。'
  }
  return ''
})

watch(
  [busy, blocking],
  () => {
    emit('busy', busy.value)
    emit('blocking', blocking.value)
  },
  { immediate: true },
)

watch(
  () => [props.open, props.mode] as const,
  ([open]) => {
    if (open) void initialize()
    else resetLocal()
  },
  { immediate: true },
)

watch(
  () => props.initialOperationRef,
  (ref) => {
    if (ref && props.open && phase.value === 'idle') {
      attachContinuation(ref)
    }
  },
)

// Switching an idle Settings tab starts that operation area cleanly.  An
// active operation is not hidden: the page disables tab changes while busy.
watch(
  () => props.view,
  () => {
    if (phase.value === 'idle') {
      resetWebdavView()
      if (
        props.open &&
        props.mode === 'settings' &&
        props.showWorkbenchStatus !== true
      ) {
        void reloadContinuityStatus()
      }
      if (
        pendingWorkbenchConfig.value &&
        showWebdavBackupSection.value &&
        !props.frozen &&
        !webdavLoading.value
      ) {
        pendingWorkbenchConfig.value = false
        openWebdavConfig()
      }
    }
  },
)

watch(
  () => props.showWorkbenchStatus,
  (value) => {
    workbenchLocalNotice.value = ''
    workbenchLocalError.value = ''
    pendingWorkbenchConfig.value = false
    if (value === true) resetContinuityState()
  },
)

watch(
  () => props.workbenchView?.viewRevision,
  () => {
    workbenchLocalNotice.value = ''
    workbenchLocalError.value = ''
  },
)

watch(
  () => props.workbenchView?.scopeCode ?? null,
  (next, previous) => {
    if (
      previous !== null &&
      next !== null &&
      previous !== next &&
      phase.value === 'preview'
    ) {
      epoch += 1
      clearPoll()
      password.value = ''
      preview.value = null
      confirmChecked.value = false
      restoreOutcome.value = 'failed'
      phase.value = 'error'
      error.value = {
        code: 'CONTINUITY_SCOPE_CHANGED',
        message: '当前目标或状态已变化，旧预览已失效，请重新选择',
        committed: false,
        nextAction: 'retry',
      }
      emit('workbench-invalidated')
    }
  },
)

watch(
  () => phase.value,
  (value) => {
    if (value === 'idle') workbenchLocalError.value = ''
  },
)

onBeforeUnmount(() => {
  disposed = true
  epoch += 1
  continuityEpoch += 1
  continuityLoading.value = false
  clearPoll()
  cancelInFlight = null
  password.value = ''
  webdavPassword.value = ''
  // A delivered WebDAV staging selection that was not consumed by a verify is
  // released here; the host refuses while an operation still owns it.
  releaseHeldWebdavSelection()
  emit('busy', false)
  emit('blocking', false)
})

function clearPoll(): void {
  if (pollTimer !== null) {
    clearTimeout(pollTimer)
    pollTimer = null
  }
  polling = false
}

function releaseHeldWebdavSelection(): void {
  const selectionId = webdavSelectionId.value
  webdavSelectionId.value = ''
  if (!selectionId) return
  void webdav.releaseWebdavSelection(selectionId).catch(() => undefined)
}

function attachContinuation(ref: unknown): void {
  if (disposed || !props.open) return
  const value = ref as Partial<MaintenanceOperationRef> | null
  if (
    !value ||
    typeof value.requestId !== 'string' ||
    !value.requestId ||
    typeof value.operationId !== 'string' ||
    !value.operationId ||
    typeof value.generation !== 'number' ||
    !Number.isSafeInteger(value.generation) ||
    value.generation <= 0 ||
    phase.value !== 'idle' ||
    pendingRequestId.value !== '' ||
    operation.value !== null
  ) {
    emit('continuation-consumed')
    return
  }
  const key = `${value.operationId}:${value.generation}:${value.requestId}`
  if (key === consumedInitialOperationKey) return
  consumedInitialOperationKey = key
  releaseHeldWebdavSelection()
  epoch += 1
  clearPoll()
  cancelInFlight = null
  kind.value = 'restore'
  continuationActive.value = true
  restoreOutcome.value = 'none'
  startupDetail.value = ''
  progress.value = { stage: '正在下载远端备份…', indeterminate: true }
  preview.value = null
  protection.value = null
  error.value = null
  backupTarget.value = null
  selection.value = null
  password.value = ''
  passwordChoice.value = null
  plaintextAcknowledged.value = false
  confirmChecked.value = false
  pendingRequestId.value = ''
  startUnconfirmed.value = false
  cancelRequested.value = false
  webdavPlaintextNotice.value = ''
  completionWarning.value = ''
  operation.value = {
    requestId: value.requestId,
    operationId: value.operationId,
    generation: value.generation,
  }
  phase.value = 'downloading'
  emit('continuation-consumed')
  schedulePoll()
}

function resetWebdavView(): void {
  webdavView.value = 'none'
  webdavLoading.value = false
  webdavError.value = ''
  webdavNotice.value = ''
  webdavSelected.value = null
  webdavVersions.value = []
  webdavFingerprint.value = ''
  webdavPassword.value = ''
  webdavBackupChoiceOpen.value = false
  backupTargetKind.value = 'local'
}

function resetLocal(): void {
  releaseHeldWebdavSelection()
  epoch += 1
  clearPoll()
  cancelInFlight = null
  phase.value = 'idle'
  kind.value = props.mode === 'setup' ? 'restore' : 'backup'
  startupDetail.value = ''
  progress.value = undefined
  preview.value = null
  protection.value = null
  error.value = null
  backupTarget.value = null
  selection.value = null
  password.value = ''
  passwordChoice.value = null
  plaintextAcknowledged.value = false
  confirmChecked.value = false
  operation.value = null
  pendingRequestId.value = ''
  startUnconfirmed.value = false
  cancelRequested.value = false
  continuationActive.value = false
  restoreOutcome.value = 'none'
  consumedInitialOperationKey = ''
  webdavPlaintextNotice.value = ''
  completionWarning.value = ''
  resetWebdavView()
  resetContinuityState()
}

function resetContinuityState(): void {
  continuityEpoch += 1
  continuityStatus.value = null
  continuityLoading.value = false
  continuityReadFailed.value = false
}

function continuityActive(myEpoch: number): boolean {
  return !disposed && props.open && myEpoch === continuityEpoch
}

async function reloadContinuityStatus(
  options: { invalidate?: boolean } = {},
): Promise<void> {
  if (disposed || !props.open || props.mode === 'setup') return
  // With the WD4 shared workbench view enabled, the old hidden WD1 panel must
  // not issue a second status read; old hosts keep the legacy path only when
  // the shared view is not requested.
  if (props.showWorkbenchStatus === true) {
    resetContinuityState()
    return
  }
  const myEpoch = ++continuityEpoch
  if (options.invalidate === true) {
    // A target/config or archive generation change must never reuse the
    // previous target's status if the next read fails.
    continuityStatus.value = null
    continuityReadFailed.value = false
  }
  if (!continuityHost) {
    continuityStatus.value = normalizeBackupContinuityStatus({
      available: false,
      state: 'unavailable',
      reasons: ['CONTINUITY_BRIDGE_UNAVAILABLE'],
    })
    continuityLoading.value = false
    return
  }
  continuityLoading.value = true
  try {
    const raw = await continuityHost.getBackupContinuityStatus()
    if (!continuityActive(myEpoch)) return
    continuityStatus.value = normalizeBackupContinuityStatus(raw)
    // Only an applicable latest successful read may clear a failed state.
    continuityReadFailed.value = false
  } catch {
    if (!continuityActive(myEpoch)) return
    // A read failure must not erase trusted success history. Keep the last
    // successful view visible with a stale notice; only when no history exists
    // show the conservative unavailable state.
    continuityReadFailed.value = true
    if (!continuityStatus.value) {
      continuityStatus.value = normalizeBackupContinuityStatus({
        available: false,
        state: 'unavailable',
        reasons: ['CONTINUITY_STATUS_UNAVAILABLE'],
      })
    }
  } finally {
    if (continuityActive(myEpoch)) continuityLoading.value = false
  }
}

async function initialize(): Promise<void> {
  resetLocal()
  const myEpoch = epoch
  kind.value = props.mode === 'setup' ? 'restore' : 'backup'
  if (props.mode === 'settings' && props.showWorkbenchStatus !== true) {
    void reloadContinuityStatus()
  }
  try {
    const state = await props.host.getStartupMaintenanceState()
    if (!active(myEpoch)) return
    if (state.state === 'recovery_required') {
      phase.value = 'recovery_required'
      startupDetail.value = state.detail ?? ''
      if (props.initialOperationRef) emit('continuation-consumed')
      return
    }
    if (props.initialOperationRef) attachContinuation(props.initialOperationRef)
  } catch {
    if (!active(myEpoch)) return
    phase.value = 'error'
    error.value = {
      code: 'HOST_UNAVAILABLE',
      message: '无法读取维护状态，请重启应用后重试',
      committed: false,
      nextAction: 'restart_app',
    }
    return
  }
  void loadWebdavConfig(myEpoch)
  if (props.mode === 'settings') void loadSchedule(myEpoch)
}

function applySchedule(value: BackupScheduleView): void {
  schedule.value = value
  scheduleEnabled.value = value.enabled
  // A legacy Nextcloud target is preserved; the page only offers an explicit
  // local/WebDAV switch and never rewrites the stored destination by itself.
  scheduleDestination.value = value.destination
  scheduleTime.value = value.local_time
  scheduleIntervalHours.value = value.interval_hours
  scheduleFolderDisplay.value = value.folder_display ?? ''
  scheduleEncrypted.value = value.encrypted
  scheduleIncludeAiConfig.value =
    value.encrypted && value.include_ai_config === true
  schedulePassword.value = ''
  schedulePlaintextAck.value = value.encrypted ? false : true
  scheduleTouched.value = false
}

async function loadSchedule(myEpoch: number): Promise<void> {
  if (!scheduleHost) return
  scheduleLoading.value = true
  scheduleError.value = ''
  try {
    const value = await scheduleHost.getBackupSchedule()
    if (!active(myEpoch)) return
    applySchedule(value)
  } catch (err) {
    if (!active(myEpoch)) return
    scheduleError.value = webdavErrorMessage(err)
  } finally {
    if (active(myEpoch)) scheduleLoading.value = false
  }
}

async function chooseScheduleFolder(): Promise<void> {
  if (!scheduleHost || scheduleLoading.value || props.frozen) return
  scheduleError.value = ''
  scheduleLoading.value = true
  const myEpoch = epoch
  try {
    const folder = await scheduleHost.chooseBackupScheduleFolder()
    if (!active(myEpoch)) return
    scheduleFolderId.value = folder.folderId
    scheduleFolderDisplay.value = folder.displayName
    scheduleDestination.value = 'local'
    scheduleTouched.value = true
  } catch (err) {
    if (!active(myEpoch)) return
    scheduleError.value = webdavErrorMessage(err)
  } finally {
    if (active(myEpoch)) scheduleLoading.value = false
  }
}

function onScheduleMode(value: 'password' | 'plaintext'): void {
  scheduleEncrypted.value = value === 'password'
  if (!scheduleEncrypted.value) scheduleIncludeAiConfig.value = false
  schedulePassword.value = ''
  schedulePlaintextAck.value = false
  scheduleTouched.value = true
}

async function saveSchedule(): Promise<void> {
  if (!scheduleHost || scheduleSaving.value || props.frozen) return
  // A legacy Nextcloud destination is preserved; only a missing target blocks
  // a save.  The teacher can explicitly switch to a local folder or WebDAV.
  if (scheduleDestination.value === '') {
    scheduleError.value = '请选择本地文件夹或 WebDAV'
    return
  }
  scheduleError.value = ''
  scheduleNotice.value = ''
  if (!/^\d{2}:\d{2}$/.test(scheduleTime.value)) {
    scheduleError.value = '请填写本地时间（HH:MM）'
    return
  }
  if (
    !Number.isInteger(scheduleIntervalHours.value) ||
    scheduleIntervalHours.value < 1
  ) {
    scheduleError.value = '备份间隔必须是正整数小时'
    return
  }
  if (scheduleEnabled.value && scheduleDestination.value === 'local'
    && !scheduleFolderId.value && !scheduleFolderDisplay.value) {
    scheduleError.value = '请选择本地备份文件夹'
    return
  }
  if (scheduleEnabled.value && scheduleEncrypted.value
    && !schedulePassword.value && !schedule.value?.encrypted) {
    scheduleError.value = '首次启用加密计划需要输入密码；密码丢失后无法恢复'
    return
  }
  if (scheduleEnabled.value && !scheduleEncrypted.value && !schedulePlaintextAck.value) {
    scheduleError.value = '请确认明文备份包含可读业务和照片'
    return
  }
  scheduleSaving.value = true
  const myEpoch = epoch
  try {
    const value = await scheduleHost.setBackupSchedule({
      enabled: scheduleEnabled.value,
      destination: scheduleDestination.value,
      local_time: scheduleTime.value,
      interval_hours: scheduleIntervalHours.value,
      folder_id: scheduleFolderId.value || undefined,
      password: scheduleEncrypted.value && schedulePassword.value
        ? schedulePassword.value
        : undefined,
      explicit_plaintext: !scheduleEncrypted.value,
      include_ai_config:
        scheduleEncrypted.value && scheduleIncludeAiConfig.value,
    })
    if (!active(myEpoch)) return
    applySchedule(value)
    scheduleNotice.value = value.enabled ? '自动备份计划已保存' : '自动备份计划已暂停'
  } catch (err) {
    if (!active(myEpoch)) return
    scheduleError.value = webdavErrorMessage(err)
  } finally {
    if (active(myEpoch)) scheduleSaving.value = false
  }
}

async function loadWebdavConfig(myEpoch: number): Promise<void> {
  try {
    const result = await webdav.getWebdavConfig()
    if (!active(myEpoch)) return
    webdavAvailable.value = result.available
    webdavConfig.value = result.config
    if (result.config.url) webdavUrl.value = result.config.url
    if (result.config.username) webdavUsername.value = result.config.username
  } catch {
    if (!active(myEpoch)) return
    webdavAvailable.value = false
    webdavConfig.value = null
  }
}

function openWebdavConfig(): void {
  if (phase.value !== 'idle' || props.frozen) return
  webdavView.value = 'config'
  webdavError.value = ''
  webdavNotice.value = ''
  webdavPassword.value = ''
  if (webdavConfig.value?.url) webdavUrl.value = webdavConfig.value.url
  if (webdavConfig.value?.username) webdavUsername.value = webdavConfig.value.username
}

function closeWebdavView(): void {
  if (webdavLoading.value) return
  resetWebdavView()
}

async function saveWebdavConfigAction(): Promise<void> {
  if (webdavLoading.value || props.frozen) return
  if (!webdavUrl.value.trim() || !webdavUsername.value.trim() || !webdavPassword.value) {
    webdavError.value = '请填写 HTTPS 地址、用户名和密码'
    return
  }
  webdavError.value = ''
  webdavNotice.value = ''
  webdavLoading.value = true
  const myEpoch = epoch
  try {
    const result = await webdav.saveWebdavConfig({
      url: webdavUrl.value.trim(),
      username: webdavUsername.value.trim(),
      password: webdavPassword.value,
    })
    if (!active(myEpoch)) return
    webdavConfig.value = result.config
    webdavPassword.value = ''
    webdavNotice.value = 'WebDAV 已连接并保存到本机'
    webdavView.value = 'none'
    clearWorkbenchLocalMessages()
    // Saving config rotates the config generation even for identical values;
    // never keep showing the old target's coverage while re-reading.
    void reloadContinuityStatus({ invalidate: true })
    emit('workbench-invalidated')
    emit('workbench-refresh')
  } catch (err) {
    if (!active(myEpoch)) return
    webdavError.value = webdavErrorMessage(err)
  } finally {
    if (active(myEpoch)) webdavLoading.value = false
  }
}

async function openWebdavVersions(): Promise<void> {
  if (!canOpenWebdavVersions.value || webdavLoading.value) return
  webdavView.value = 'versions'
  webdavError.value = ''
  webdavNotice.value = ''
  webdavSelected.value = null
  webdavVersions.value = []
  webdavLoading.value = true
  const myEpoch = epoch
  try {
    const result = await webdav.listWebdavVersions()
    if (!active(myEpoch)) return
    webdavVersions.value = result.versions
    webdavFingerprint.value = result.endpointFingerprint
    emit('workbench-refresh')
    if (result.versions.length === 0) {
      webdavNotice.value = '远端还没有可恢复的备份版本'
    }
  } catch (err) {
    if (!active(myEpoch)) return
    webdavError.value = webdavErrorMessage(err)
  } finally {
    if (active(myEpoch)) webdavLoading.value = false
  }
}

function selectWebdavVersion(version: WebdavVersionView): void {
  if (webdavLoading.value || props.frozen) return
  webdavSelected.value = version
  webdavError.value = ''
}

async function downloadWebdavVersion(): Promise<void> {
  const chosen = webdavSelected.value
  if (!chosen || webdavLoading.value || props.frozen) return
  if (!webdavFingerprint.value) {
    webdavError.value = '请重新读取远端版本列表'
    return
  }
  releaseHeldWebdavSelection()
  webdavError.value = ''
  webdavPlaintextNotice.value = ''
  webdavView.value = 'none'
  kind.value = 'restore'
  await beginStart('downloading', (requestId) =>
    webdav.startWebdavDownload({
      requestId,
      versionName: chosen.name,
      endpointFingerprint: webdavFingerprint.value,
    }),
  )
}

function openWebdavBackupChoice(): void {
  if (!canStartWebdavBackup.value) return
  webdavError.value = ''
  webdavNotice.value = ''
  webdavPassword.value = ''
  kind.value = 'backup'
  backupTargetKind.value = 'webdav'
  webdavBackupChoiceOpen.value = true
  passwordChoice.value = null
  password.value = ''
  plaintextAcknowledged.value = false
  phase.value = 'password'
}

async function startWebdavBackup(): Promise<void> {
  const choice = passwordChoice.value
  if (choice !== 'password' && choice !== 'plaintext') return
  if (choice === 'password' && !password.value) return
  if (choice === 'plaintext' && !plaintextAcknowledged.value) return
  const secret = choice === 'password' ? password.value : null
  password.value = ''
  backupTargetKind.value = 'webdav'
  await beginStart('creating', (requestId) =>
    webdav.startWebdavBackup({
      requestId,
      password: secret,
      explicitPlaintext: choice === 'plaintext',
      includeAiConfig: aiIncluded(),
    }),
  )
}

function webdavErrorMessage(err: unknown): string {
  // Never interpolate arbitrary host text into a teacher-facing error; use
  // the fixed code-to-text map and a conservative fallback.
  return webdavErrorText(err)
}

function formatSize(bytes: number): string {

  if (!Number.isFinite(bytes) || bytes <= 0) return '—'
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(1)} GiB`
  if (bytes >= 1024 ** 2) return `${(bytes / 1024 ** 2).toFixed(1)} MiB`
  if (bytes >= 1024) return `${Math.round(bytes / 1024)} KiB`
  return `${bytes} B`
}

function active(myEpoch: number): boolean {
  return !disposed && props.open && myEpoch === epoch
}

function statusMatches(status: MaintenanceStatus): boolean {
  if (disposed || !props.open || status.stale) return false
  if (pendingRequestId.value) {
    return statusMatchesRef({ requestId: pendingRequestId.value }, status)
  }
  if (operation.value) {
    return statusMatchesRef(
      {
        operationId: operation.value.operationId,
        generation: operation.value.generation,
      },
      status,
    )
  }
  return false
}

async function chooseBackupTarget(): Promise<void> {
  if (!canStartBackup.value || phase.value !== 'idle') return
  error.value = null
  progress.value = { stage: '正在打开本地保存位置…', indeterminate: true }
  phase.value = 'selecting'
  const myEpoch = epoch
  try {
    const result = await props.host.chooseBackupTarget()
    if (!active(myEpoch)) return
    if (!result.ok) {
      phase.value = 'idle'
      progress.value = undefined
      return
    }
    backupTarget.value = result.target
    kind.value = 'backup'
    passwordChoice.value = null
    password.value = ''
    plaintextAcknowledged.value = false
    phase.value = 'password'
    progress.value = undefined
  } catch {
    if (!active(myEpoch)) return
    phase.value = 'error'
    progress.value = undefined
    error.value = {
      code: 'HOST_UNAVAILABLE',
      message: '无法打开本地保存位置，请稍后重试',
      committed: false,
      nextAction: 'retry',
    }
  }
}

async function chooseRestoreSource(): Promise<void> {
  if (!canStartRestore.value || phase.value !== 'idle') return
  error.value = null
  progress.value = { stage: '正在打开本地备份文件…', indeterminate: true }
  phase.value = 'selecting'
  const myEpoch = epoch
  try {
    const result = await props.host.chooseRestoreSource()
    if (!active(myEpoch)) return
    if (!result.ok) {
      phase.value = 'idle'
      progress.value = undefined
      return
    }
    selection.value = result.selection
    kind.value = 'restore'
    password.value = ''
    progress.value = undefined
    if (result.selection.encrypted) {
      phase.value = 'password'
    } else {
      await startRestoreVerify()
    }
  } catch {
    if (!active(myEpoch)) return
    phase.value = 'error'
    progress.value = undefined
    error.value = {
      code: 'HOST_UNAVAILABLE',
      message: '无法打开本地备份文件，请稍后重试',
      committed: false,
      nextAction: 'retry',
    }
  }
}

function choosePasswordMode(value: 'password' | 'plaintext'): void {
  if (phase.value !== 'password' || kind.value !== 'backup') return
  passwordChoice.value = value
  plaintextAcknowledged.value = false
  password.value = ''
  error.value = null
}

function onPasswordMode(value: unknown): void {
  if (value === 'password' || value === 'plaintext') {
    choosePasswordMode(value)
  }
}

/**
 * The AI inclusion flag is only ever honoured for a password-encrypted package.
 * A plaintext package can never carry the provider key, so this returns false
 * for a plaintext choice regardless of any stale checkbox state.
 */
function aiIncluded(): boolean {
  return includeAiConfig.value && passwordChoice.value === 'password'
}

async function submitCredentials(): Promise<void> {
  if (phase.value !== 'password' || props.frozen) return
  if (kind.value === 'backup') {
    if (passwordChoice.value === null) {
      error.value = {
        code: 'PASSWORD_MODE_REQUIRED',
        message: '请选择是否使用密码加密',
        committed: false,
        nextAction: 'retry',
      }
      return
    }
    if (passwordChoice.value === 'password' && !password.value) {
      error.value = {
        code: 'PASSWORD_REQUIRED',
        message: '请输入密码；不会自动降级为明文',
        committed: false,
        nextAction: 'retry',
      }
      return
    }
    if (
      passwordChoice.value === 'plaintext' &&
      !plaintextAcknowledged.value
    ) {
      error.value = {
        code: 'PLAINTEXT_NOT_ACKNOWLEDGED',
        message: '请确认明文备份包含可读业务和照片',
        committed: false,
        nextAction: 'retry',
      }
      return
    }
    if (backupTargetKind.value === 'webdav') {
      await startWebdavBackup()
      return
    }

    await startBackup()
    return
  }
  if (selection.value?.encrypted && !password.value) {
    error.value = {
      code: 'PASSWORD_REQUIRED',
      message: '请输入备份密码',
      committed: false,
      nextAction: 'retry_password',
    }
    return
  }
  await startRestoreVerify()
}

async function startBackup(): Promise<void> {
  if (!backupTarget.value || phase.value !== 'password') return
  const target = backupTarget.value
  const choice = passwordChoice.value
  if (choice === null) return
  const secret = choice === 'password' ? password.value : null
  if (choice === 'password' && !secret) return
  if (choice === 'plaintext' && !plaintextAcknowledged.value) return
  kind.value = 'backup'
  backupTargetKind.value = 'local'
  await beginStart('creating', (requestId) =>
    props.host.startBackup({
      requestId,
      targetId: target.targetId,
      password: secret,
      explicitPlaintext: choice === 'plaintext',
      includeAiConfig: aiIncluded(),
    }),
  )
}

async function startRestoreVerify(): Promise<void> {
  if (!selection.value) return
  if (selection.value.encrypted && !password.value) return
  const selected = selection.value
  const secret = selected.encrypted ? password.value : null
  kind.value = 'restore'
  await beginStart('verifying', (requestId) =>
    props.host.startRestoreVerify({
      requestId,
      selectionId: selected.selectionId,
      password: secret,
    }),
  )
}

async function beginStart(
  startingPhase: 'creating' | 'verifying' | 'downloading',
  call: (requestId: string) => Promise<MaintenanceOperationRef>,
): Promise<void> {
  const requestId = newRequestId()
  const myEpoch = ++epoch
  pendingRequestId.value = requestId
  startUnconfirmed.value = false
  operation.value = null
  error.value = null
  cancelRequested.value = false
  phase.value = startingPhase
  progress.value = {
    stage:
      startingPhase === 'creating'
        ? '正在创建完整备份，请稍候…'
        : startingPhase === 'downloading'
          ? '正在下载远端备份…'
          : '正在校验备份并准备预览…',
    indeterminate: true,
  }
  password.value = ''
  try {
    const ref = await call(requestId)
    if (!active(myEpoch)) return
    if (!ref || ref.requestId !== requestId || !ref.operationId) {
      await queryPendingStart(myEpoch)
      return
    }
    operation.value = ref
    pendingRequestId.value = ''
    schedulePoll()
  } catch {
    if (!active(myEpoch)) return
    await queryPendingStart(myEpoch)
  }
}

async function queryPendingStart(myEpoch: number): Promise<void> {
  const requestId = pendingRequestId.value
  if (!requestId) return
  startUnconfirmed.value = true
  progress.value = {
    stage: '开始结果待核对，正在按同一请求查询…',
    indeterminate: true,
  }
  try {
    const result = await props.host.queryMaintenance({ requestId })
    if (!active(myEpoch) || pendingRequestId.value !== requestId) return
    if (result.state === 'found') {
      adoptStatus(result.status)
      return
    }
  } catch {
    // Keep the same request pending; never start a second side effect.
  }
  if (!active(myEpoch)) return
  startUnconfirmed.value = true
  progress.value = {
    stage: '开始结果尚未确认，请继续查询；不会重复发起操作',
    indeterminate: true,
  }
  schedulePoll()
}

async function recheckStart(): Promise<void> {
  if (!pendingRequestId.value || props.frozen) return
  await queryPendingStart(epoch)
}

async function refreshStatus(): Promise<void> {
  if (disposed || !props.open || polling) return
  const ref = pendingRequestId.value
    ? { requestId: pendingRequestId.value }
    : operation.value
      ? {
          operationId: operation.value.operationId,
          generation: operation.value.generation,
        }
      : null
  if (!ref) return
  polling = true
  try {
    const result = await props.host.queryMaintenance(ref)
    if (disposed || !props.open) return
    if (result.state === 'found') adoptStatus(result.status)
  } catch {
    // A lost/late status reply changes nothing; the next poll/retry may answer.
  } finally {
    polling = false
  }
}

function schedulePoll(): void {
  clearPoll()
  if (disposed || !props.open) return
  pollTimer = setTimeout(() => {
    pollTimer = null
    void refreshStatus().then(() => {
      if (
        !disposed &&
        props.open &&
        (pendingRequestId.value !== '' || shouldPoll(phase.value))
      ) {
        schedulePoll()
      }
    })
  }, POLL_MS)
}

function shouldPoll(value: MaintenancePhase): boolean {
  return (
    pendingRequestId.value !== '' ||
    value === 'creating' ||
    value === 'verifying' ||
    value === 'downloading' ||
    value === 'waiting' ||
    value === 'protection' ||
    value === 'switching' ||
    value === 'reopening'
  )
}

function adoptStatus(status: MaintenanceStatus): void {
  if (!statusMatches(status)) return
  if (isTerminalPhase(phase.value)) return
  const sameOperation =
    operation.value !== null &&
    status.operationId === operation.value.operationId &&
    status.generation === operation.value.generation
  if (
    sameOperation &&
    status.error?.code !== 'WRONG_PASSWORD' &&
    isPhaseRegression(phase.value, status.phase)
  ) {
    return
  }
  if (!operation.value) {
    operation.value = operationRefOf(status)
  }
  pendingRequestId.value = operation.value ? '' : pendingRequestId.value
  startUnconfirmed.value = false
  progress.value = status.progress
  if (status.preview) preview.value = status.preview
  if (status.protection) protection.value = status.protection
  if (status.error) error.value = status.error
  if (typeof status.cancelRequested === 'boolean') {
    cancelRequested.value = status.cancelRequested
  }
  if (status.phase === 'password' && status.error?.code === 'WRONG_PASSWORD') {
    phase.value = 'password'
    password.value = ''
    error.value = status.error
    operation.value = null
    pendingRequestId.value = ''
    restoreOutcome.value = 'none'
    clearPoll()
    return
  }
  if (status.phase === 'downloaded') {
    // A WebDAV version finished downloading into private staging.  This is a
    // hand-off, not a restore: continue with the same verify/preview/confirm
    // chain the local flow uses, and keep the selection for a wrong-password
    // retry (the host retains its staging).
    clearPoll()
    password.value = ''
    operation.value = null
    pendingRequestId.value = ''
    const handed = status.selection
    if (!handed) {
      phase.value = 'error'
      error.value = {
        code: 'WEBDAV_DOWNLOAD_FAILED',
        message: '远端备份未返回可恢复的选择，请重新下载',
        committed: false,
        nextAction: 'retry',
      }
      return
    }
    selection.value = handed
    webdavSelectionId.value = handed.selectionId
    kind.value = 'restore'
    restoreOutcome.value = 'none'
    if (handed.encrypted) {
      webdavPlaintextNotice.value = ''
      phase.value = 'password'
    } else {
      // 2026-11-26 decision: a no-password remote package is a clear,
      // explicitly shown state — never a silent downgrade of the encrypted
      // flow.  TLS and integrity protections are unchanged; a verify failure
      // still leaves the current archive untouched.
      webdavPlaintextNotice.value =
        '所选远端备份未加密（无密码备份）：传输仍受 TLS 保护，但文件内容可被读取。' +
        '已按无密码备份继续校验；密码备份仍会要求输入正确密码。'
      void startRestoreVerify()
    }
    return
  }
  phase.value = status.phase
  if (status.phase === 'preview') {
    clearPoll()
    restoreOutcome.value = 'none'
    return
  }
  if (status.phase === 'completed') {
    complete(status)
    return
  }
  if (status.phase === 'cancelled') {
    clearPoll()
    password.value = ''
    preview.value = null
    confirmChecked.value = false
    operation.value = null
    pendingRequestId.value = ''
    selection.value = null
    releaseHeldWebdavSelection()
    continuationActive.value = false
    restoreOutcome.value = 'none'
    void reloadContinuityStatus()
    return
  }
  if (status.phase === 'error') {
    clearPoll()
    password.value = ''
    preview.value = null
    confirmChecked.value = false
    pendingRequestId.value = ''
    selection.value = null
    releaseHeldWebdavSelection()
    continuationActive.value = false
    const code = status.error?.code
    restoreOutcome.value =
      kind.value === 'restore'
        ? isRestorePendingCode(code)
          ? 'restored_pending'
          : code === 'REOPEN_FAILED'
            ? 'reopen_failed'
            : 'failed'
        : 'none'
    if (
      kind.value === 'restore' &&
      status.error?.committed === true &&
      status.reopened !== true
    ) {
      const blockedCode = code || 'REOPEN_FAILED'
      emit(
        'recovery-blocked',
        blockedCode === 'CONTINUITY_COMMIT_PENDING' ||
          blockedCode === 'CONTINUITY_COMMIT_STALE' ||
          restoreOutcome.value === 'restored_pending',
        blockedCode,
        operationKeyOf(status),
      )
    }
    void reloadContinuityStatus()
    return
  }
}

/**
 * Teacher-facing text for the host's non-fatal restore/backup warnings.  Only
 * fixed, known keys are mapped; the AI ones matter because an opted-in key that
 * could not be re-sealed onto this machine must be re-entered by hand.
 */
function aiWarningText(warnings: string[], kind: 'backup' | 'restore'): string {
  const labels: Record<string, string> = {
    ai_key_password_mismatch:
      '备份中的 AI 密钥无法用本次密码解开，未恢复 AI 密钥；请在设置中重新填写密钥',
    ai_key_needs_password:
      '该备份含 AI 密钥，但本次没有可用密码，未恢复 AI 密钥；请重新填写密钥',
    ai_key_no_target_profile:
      '恢复后的档案没有 AI 配置，未写入 AI 密钥；请在设置中重新填写',
    ai_key_reseal_failed:
      '恢复后的 AI 密钥无法在本机重新保存，请到设置中重新填写密钥',
    ai_key_target_mismatch:
      '备份中的 AI 密钥不属于恢复后的档案，未写入；请在设置中重新填写',
    credential_unavailable:
      '本机保存的 AI 密钥不可用，请在设置中重新填写',
    continuity_state_pending:
      '接续状态待核对，请以当前备份状态为准；不会自动重装或上传',
    receipt_archive_pending:
      '恢复完成记录待核对，请以当前备份状态为准；不会自动重装或上传',
  }
  const known = warnings
    .map((key) => labels[key])
    .filter((text): text is string => typeof text === 'string')
  if (known.length) return [...new Set(known)].join('；')
  return kind === 'restore'
    ? '恢复已完成，但部分附加项目待核对，请在设置中核对'
    : '备份已完成，但部分附加项目未包含，请在设置中核对'
}

function operationKeyOf(status: MaintenanceStatus): string {
  return `${status.operationId ?? status.requestId}:${status.generation}`
}

function complete(status: MaintenanceStatus): void {
  clearPoll()
  password.value = ''
  // Non-fatal host notices (e.g. an opted-in AI key that could not be re-sealed,
  // or a legacy package that never carried one) are surfaced here and kept
  // visible on the completion/error screen, never silently dropped.
  const hostWarnings = (status as { warnings?: unknown }).warnings
  const warnings = Array.isArray(hostWarnings)
    ? hostWarnings.filter((item): item is string => typeof item === 'string')
    : []
  completionWarning.value = warnings.length
    ? aiWarningText(warnings, kind.value)
    : ''
  if (kind.value === 'restore' && status.reopened !== true) {
    restoreOutcome.value = 'reopen_failed'
    preview.value = null
    confirmChecked.value = false
    releaseHeldWebdavSelection()
    phase.value = 'error'
    error.value = {
      code: 'REOPEN_FAILED',
      message: REOPEN_FAILED_MESSAGE,
      committed: true,
      nextAction: 'restart_app',
    }
    emit('recovery-blocked', false, 'REOPEN_FAILED', operationKeyOf(status))
    void reloadContinuityStatus({ invalidate: true })
    return
  }
  const restorePendingWarning =
    kind.value === 'restore' &&
    warnings.some(
      (item) =>
        item === 'continuity_state_pending' || item === 'receipt_archive_pending',
    )
  restoreOutcome.value =
    kind.value === 'restore'
      ? restorePendingWarning
        ? 'restored_pending'
        : 'restored'
      : 'none'
  phase.value = 'completed'
  const completion: MaintenanceCompletion = {
    kind: kind.value,
    requestId: status.requestId,
    operationId: status.operationId,
    committed: true,
    reopened: kind.value === 'restore' ? status.reopened === true : false,
    protectionDisplay: protection.value?.displayText,
  }
  if (kind.value === 'backup') {
    completion.target = backupTargetKind.value
  }
  if (warnings.length) completion.warnings = warnings
  emit('completed', completion)
  if (completion.kind === 'restore' && completion.reopened) {
    // The parent owns the single post-restore identity/workbench handoff.
    emit(
      'recovered',
      restoreOutcome.value === 'restored_pending',
      operationKeyOf(status),
    )
    void reloadContinuityStatus({ invalidate: true })
    return
  }
  void reloadContinuityStatus({
    invalidate: completion.kind === 'restore',
  })
  if (completion.kind === 'restore') emit('workbench-invalidated')
  emit('workbench-refresh')
}

function clearWorkbenchLocalMessages(): void {
  workbenchLocalNotice.value = ''
  workbenchLocalError.value = ''
}

function onWorkbenchManualBackup(): void {
  clearWorkbenchLocalMessages()
  if (workbenchPanelLockReason.value) {
    workbenchLocalError.value = workbenchPanelLockReason.value
    return
  }
  if (canStartWebdavBackup.value) {
    openWebdavBackupChoice()
    return
  }
  if (!webdavAvailable.value) {
    workbenchLocalError.value =
      '当前环境未提供 WebDAV 配置；仍可使用本地备份与恢复。'
    return
  }
  if (props.embedded && !showWebdavBackupSection.value) {
    pendingWorkbenchConfig.value = true
    emit('workbench-open-settings')
    return
  }
  openWebdavConfig()
  workbenchLocalNotice.value = '请先核对并保存 WebDAV 设置，再开始手动备份。'
}

function onWorkbenchOpenSettings(): void {
  clearWorkbenchLocalMessages()
  if (workbenchPanelLockReason.value) {
    workbenchLocalError.value = workbenchPanelLockReason.value
    return
  }
  if (!webdavAvailable.value) {
    workbenchLocalError.value =
      '当前环境未提供 WebDAV 配置；仍可使用本地备份与恢复。'
    return
  }
  if (!props.embedded) {
    openWebdavConfig()
    return
  }
  if (showWebdavBackupSection.value) {
    openWebdavConfig()
    return
  }
  pendingWorkbenchConfig.value = true
  emit('workbench-open-settings')
}

async function confirmRestoreAction(): Promise<void> {
  if (!canConfirmPreview.value || !preview.value || !operation.value) return
  const previewOperation = operation.value
  const requestId = newRequestId()
  const myEpoch = ++epoch
  pendingRequestId.value = requestId
  startUnconfirmed.value = false
  phase.value = 'waiting'
  progress.value = {
    stage: '正在保存当前工作并等待已接受操作完成…',
    indeterminate: true,
  }
  error.value = null
  try {
    const ref = await props.host.confirmRestore({
      requestId,
      operationId: previewOperation.operationId,
      generation: previewOperation.generation,
      confirmationToken: preview.value.confirmationToken,
    })
    if (!active(myEpoch)) return
    const validReply =
      ref !== null &&
      ref.requestId === requestId &&
      ref.operationId === previewOperation.operationId &&
      ref.generation >= previewOperation.generation
    if (validReply) {
      operation.value = {
        requestId,
        operationId: previewOperation.operationId,
        generation: ref.generation,
      }
      pendingRequestId.value = ''
      schedulePoll()
      return
    }
    await queryPendingConfirm(myEpoch, requestId)
  } catch {
    if (!active(myEpoch)) return
    await queryPendingConfirm(myEpoch, requestId)
  }
}

async function queryPendingConfirm(
  myEpoch: number,
  requestId: string,
): Promise<void> {
  try {
    const result = await props.host.queryMaintenance({ requestId })
    if (!active(myEpoch) || pendingRequestId.value !== requestId) return
    if (result.state === 'found') {
      adoptStatus(result.status)
      return
    }
  } catch {
    // Keep waiting on the same confirm request; never send a second confirm.
  }
  if (!active(myEpoch)) return
  startUnconfirmed.value = true
  phase.value = 'waiting'
  progress.value = {
    stage: '确认结果尚未返回，正在按同一请求核对；不会重复提交',
    indeterminate: true,
  }
  schedulePoll()
}

async function cancel(): Promise<void> {
  if (!canCancel.value) return
  if (phase.value === 'selecting') {
    epoch += 1
    phase.value = 'idle'
    progress.value = undefined
    return
  }
  if (phase.value === 'password' && !operation.value && !pendingRequestId.value) {
    epoch += 1
    if (kind.value === 'restore') releaseHeldWebdavSelection()
    phase.value = 'idle'
    preview.value = null
    selection.value = null
    backupTarget.value = null
    password.value = ''
    passwordChoice.value = null
    plaintextAcknowledged.value = false
    error.value = null
    webdavBackupChoiceOpen.value = false
    webdavPlaintextNotice.value = ''
    backupTargetKind.value = 'local'
    continuationActive.value = false
    restoreOutcome.value = 'none'
    return
  }
  if (cancelInFlight) return cancelInFlight
  const ref = pendingRequestId.value
    ? { requestId: pendingRequestId.value }
    : operation.value
      ? {
          operationId: operation.value.operationId,
          generation: operation.value.generation,
        }
      : null
  if (!ref) {
    epoch += 1
    phase.value = 'idle'
    return
  }
  const myEpoch = ++epoch
  const inFlight = performCancel(myEpoch, ref)
  cancelInFlight = inFlight
  try {
    await inFlight
  } finally {
    if (cancelInFlight === inFlight) cancelInFlight = null
  }
}

function cancelStillCurrent(
  myEpoch: number,
  ref:
    | { requestId: string }
    | { operationId: string; generation: number },
): boolean {
  if (disposed || !props.open || myEpoch !== epoch) return false
  if ('operationId' in ref) {
    return (
      operation.value?.operationId === ref.operationId &&
      operation.value?.generation === ref.generation
    )
  }
  return (
    pendingRequestId.value === ref.requestId ||
    operation.value?.requestId === ref.requestId
  )
}

async function performCancel(
  myEpoch: number,
  ref:
    | { requestId: string }
    | { operationId: string; generation: number },
): Promise<void> {
  cancelRequested.value = true
  if (phase.value === 'switching' || phase.value === 'reopening') {
    progress.value = {
      stage: '正在完成，无法安全取消，请等待终态…',
      indeterminate: true,
    }
  }
  try {
    const ack = await props.host.cancelMaintenance(ref)
    if (!cancelStillCurrent(myEpoch, ref)) return
    if (ack.state === 'completed') {
      cancelRequested.value = true
      await refreshStatus()
      if (!disposed && !isTerminalPhase(phase.value)) schedulePoll()
      return
    }
    if (ack.state === 'too_late') {
      phase.value = 'switching'
      cancelRequested.value = true
      progress.value = {
        stage: '操作已进入完成阶段，正在等待终态…',
        indeterminate: true,
      }
      schedulePoll()
      return
    }
    if (ack.state === 'cancelled') {
      epoch += 1
      phase.value = 'cancelled'
      clearPoll()
      password.value = ''
      preview.value = null
      confirmChecked.value = false
      operation.value = null
      pendingRequestId.value = ''
      selection.value = null
      releaseHeldWebdavSelection()
      continuationActive.value = false
      restoreOutcome.value = 'none'
      progress.value = undefined
      return
    }
    // unknown / not accepted: keep the current state; no fake cancellation.
    if (!disposed) schedulePoll()
  } catch {
    if (!cancelStillCurrent(myEpoch, ref)) return
    // A lost cancel reply is not a cancel; keep polling the operation.
    schedulePoll()
  }
}

async function recheck(): Promise<void> {
  if (pendingRequestId.value) {
    await recheckStart()
  } else {
    await refreshStatus()
  }
}

function close(): void {
  if (!canClose.value) return
  emit('update:open', false)
  resetLocal()
}

/**
 * Shell props for the wrapper element.  In embedded mode the wrapper is a plain
 * ``div`` and none of the dialog-only props apply; in dialog mode the original
 * ElDialog props are passed through unchanged.
 */
const shellProps = computed(() => {
  if (props.embedded) return {}
  return {
    'model-value': props.open,
    title: title.value,
    width: '900px',
    'close-on-click-modal': false,
    'close-on-press-escape': false,
    'show-close': canClose.value,
  }
})

function onDialogValue(value: boolean): void {
  if (props.embedded) return
  if (value) {
    emit('update:open', true)
    return
  }
  close()
}
</script>

<template>
  <!--
    Embedded mode renders the identical content in a plain container instead of
    a dialog, so a host page (Settings) controls page placement and chrome.  The
    component's behavior, host contract and emits are unchanged either way.
  -->
  <component
    :is="props.embedded ? 'div' : 'el-dialog'"
    v-bind="shellProps"
    data-d1="backup-restore-panel"
    @update:model-value="onDialogValue"
  >
    <div class="backup-panel" :class="{ 'backup-panel-embedded': props.embedded }">
      <div class="kgm-page-layout">
        <div class="kgm-page-main">
          <div class="kgm-sheet">
            <div class="kgm-sheet-header">{{ kind === 'backup' ? '创建完整备份' : title }}</div>
            <div class="kgm-preview-wrap">
              <table class="kgm-preview-table" data-d1="backup-status-table">
                <thead>
                  <tr><th>操作</th><th>当前状态</th><th>进度</th></tr>
                </thead>
                <tbody>
                  <tr data-d1="backup-operation-status">
                    <td>{{ operationLabel }}</td>
                    <td>{{ title }}</td>
                    <td>{{ progressText || '—' }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>

          <div
            v-if="props.mode !== 'setup' && props.showWorkbenchStatus === true"
            class="kgm-sheet"
            data-d1="backup-workbench-detail"
          >
            <div class="kgm-sheet-header">本机备份与接续状态</div>
            <BackupWorkbenchStatus
              :view="props.workbenchView ?? null"
              :loading="props.workbenchLoading === true"
              :read-failed="props.workbenchReadFailed === true"
              :unsaved-input="props.workbenchUnsavedInput === true"
              :frozen="props.frozen === true"
              :panel-locked="workbenchPanelLockReason !== ''"
              :panel-locked-reason="workbenchPanelLockReason"
              :busy-action="props.workbenchBusyAction ?? null"
              :action-notice="workbenchActionNotice"
              :action-error="workbenchActionError"
              @refresh="emit('workbench-refresh')"
              @check="emit('workbench-check')"
              @confirm-consent="(binding) => emit('workbench-consent', binding)"
              @confirm-empty-root="(binding) => emit('workbench-empty-root', binding)"
              @verify-remote="(binding, password) => emit('workbench-verify-remote', binding, password)"
              @continue-work="(binding) => emit('workbench-continue-work', binding)"
              @manual-backup="onWorkbenchManualBackup"
              @open-settings="onWorkbenchOpenSettings"
              @hold-refresh="(held) => emit('workbench-hold-refresh', held)"
            />
          </div>

          <div
            v-if="props.mode !== 'setup' && props.showWorkbenchStatus !== true"
            class="kgm-sheet"
            data-d1="backup-continuity"
          >
            <div class="kgm-sheet-header">备份状态（只读）</div>
            <p
              v-if="continuityLoading && !continuityPresentation"
              class="muted"
              data-d1="backup-continuity-loading"
            >
              正在读取备份状态…
            </p>
            <template v-if="continuityPresentation">
              <el-alert
                :type="continuityPresentation.tone"
                :closable="false"
                data-d1="backup-continuity-state"
                :title="continuityPresentation.headline"
                :description="continuityPresentation.detail || undefined"
              />
              <p
                v-for="(fact, index) in continuityPresentation.facts"
                :key="index"
                class="muted"
                :data-d1="`backup-continuity-fact-${index}`"
              >
                {{ fact }}
              </p>
            </template>
            <p class="muted" data-d1="backup-unsaved-notice">
              {{ continuityUnsavedNotice }}
            </p>
          </div>

          <el-alert
            v-if="phase === 'recovery_required'"
            type="error"
            :closable="false"
            data-d1="backup-recovery-required"
            title="上次恢复状态未确认，已停止写入"
            :description="startupDetail || '请重启应用，并按提示处理上次恢复；不会自动猜测成功。'"
          />

          <template v-if="phase === 'idle'">
            <template v-if="showTransferSection">
              <div
                v-if="showLocalBackupSection && props.mode === 'settings'"
                class="kgm-sheet"
                data-d1="backup-local-backup"
              >
                <div class="kgm-sheet-header">备份到本地</div>
                <p class="muted sheet-note">
                  创建完整备份并保存到本机文件夹。备份包含全部受管业务、设置、历史与照片；
                  每次创建独立完整备份，不会删除或改写已有版本。
                </p>
                <div class="kgm-preview-wrap">
                  <table class="kgm-preview-table" data-d1="backup-local-backup-table">
                    <thead>
                      <tr><th>操作</th><th>说明</th><th>当前阶段</th></tr>
                    </thead>
                    <tbody>
                      <tr data-d1="backup-operation-backup">
                        <td>完整备份</td>
                        <td>选择本地保存位置后，再明确选择密码加密或明文。</td>
                        <td>可在右侧创建</td>
                      </tr>
                    </tbody>
                  </table>
                </div>
              </div>

              <div
                v-if="showLocalRestoreSection"
                class="kgm-sheet"
                data-d1="backup-local-restore"
              >
                <div class="kgm-sheet-header">从本地备份恢复</div>
                <p class="muted sheet-note">
                  选择一个本地备份文件；校验后先显示预览，再确认替换并保留恢复前的完整保护副本。
                  旧版完整备份和旧增量备份都可选择恢复，原文件不会被修改或删除。
                </p>
                <div class="kgm-preview-wrap">
                  <table class="kgm-preview-table" data-d1="backup-local-restore-table">
                    <thead>
                      <tr><th>操作</th><th>说明</th><th>当前阶段</th></tr>
                    </thead>
                    <tbody>
                      <tr data-d1="backup-operation-restore">
                        <td>从本地备份恢复</td>
                        <td>校验后先显示预览，再确认替换并保留保护副本。</td>
                        <td>可在右侧校验</td>
                      </tr>
                    </tbody>
                  </table>
                </div>
              </div>

              <div
                v-if="showWebdavSection"
                class="kgm-sheet"
                data-d1="backup-webdav-section"
              >
                <div class="kgm-sheet-header" data-d1="backup-webdav-header">
                  {{
                    showWebdavBackupSection && !showWebdavRestoreSection
                      ? '备份到 WebDAV'
                      : showWebdavRestoreSection && !showWebdavBackupSection
                        ? '从 WebDAV 恢复'
                        : 'WebDAV 远端备份与恢复'
                  }}
                </div>
                <p class="muted sheet-note">
                  远端备份可选择密码加密或不加密；不加密的远端文件包含可读业务和照片。
                  WebDAV 密码只保存在本机受保护存储，不会写入备份包或日志。
                  旧版完整备份和旧增量备份都可下载并校验恢复；缺少前序版本时会明确提示备份链已断。
                </p>
                <el-alert
                  v-if="webdavError"
                  type="error"
                  :closable="false"
                  role="alert"
                  data-d1="backup-webdav-error"
                  :title="webdavError"
                />
                <el-alert
                  v-if="webdavNotice"
                  type="success"
                  :closable="false"
                  data-d1="backup-webdav-notice"
                  :title="webdavNotice"
                />

                <div v-if="webdavView === 'config'" class="preview" data-d1="backup-webdav-config">
                  <p class="muted">请输入 WebDAV 的 HTTPS 地址、用户名和密码。保存前会先连接并校验目录。</p>
                  <div class="webdav-field">
                    <span class="muted">https 地址（集合目录）</span>
                    <el-input
                      v-model="webdavUrl"
                      :disabled="props.frozen || webdavLoading"
                      data-d1="backup-webdav-url"
                      placeholder="https://example.com/dav/kgm-backups/"
                    />
                  </div>
                  <div class="webdav-field">
                    <span class="muted">用户名</span>
                    <el-input
                      v-model="webdavUsername"
                      :disabled="props.frozen || webdavLoading"
                      data-d1="backup-webdav-username"
                      autocomplete="username"
                    />
                  </div>
                  <div class="webdav-field">
                    <span class="muted">密码</span>
                    <el-input
                      v-model="webdavPassword"
                      type="password"
                      autocomplete="new-password"
                      :disabled="props.frozen || webdavLoading"
                      data-d1="backup-webdav-password"
                    />
                  </div>
                  <div class="actions">
                    <el-button
                      type="primary"
                      :loading="webdavLoading"
                      :disabled="props.frozen"
                      data-d1="backup-webdav-save"
                      @click="saveWebdavConfigAction"
                    >
                      连接并保存到本机
                    </el-button>
                    <el-button :disabled="webdavLoading" data-d1="backup-webdav-cancel" @click="closeWebdavView">
                      取消
                    </el-button>
                  </div>
                </div>

                <div
                  v-else-if="webdavView === 'versions' && showWebdavRestoreSection"
                  class="preview"
                  data-d1="backup-webdav-versions"
                >
                  <p class="muted">选择一个远端版本，下载到独立暂存后再走本地校验、预览和确认替换。</p>
                  <el-alert
                    v-if="webdavLoading"
                    type="info"
                    :closable="false"
                    title="正在读取远端版本列表…"
                  />
                  <div v-if="webdavVersions.length" class="kgm-preview-wrap">
                    <table class="kgm-preview-table" data-d1="backup-webdav-version-table">
                      <thead>
                        <tr><th>版本文件</th><th>大小</th><th>选择</th></tr>
                      </thead>
                      <tbody>
                        <tr v-for="version in webdavVersions" :key="version.name">
                          <td>
                            {{ version.name }}
                            <span v-if="version.modifiedAt" class="muted"> · {{ formatBackupDisplayDate(version.modifiedAt) }}</span>
                          </td>
                          <td>{{ formatSize(version.size) }}</td>
                          <td>
                            <el-radio
                              :model-value="webdavSelected?.name ?? ''"
                              :value="version.name"
                              :disabled="props.frozen || webdavLoading"
                              :data-d1="`backup-webdav-version-${version.name}`"
                              @update:model-value="selectWebdavVersion(version)"
                            >
                              选择
                            </el-radio>
                          </td>
                        </tr>
                      </tbody>
                    </table>
                  </div>
                  <div class="actions">
                    <el-button
                      type="primary"
                      :disabled="!webdavSelected || props.frozen || webdavLoading"
                      data-d1="backup-webdav-download"
                      @click="downloadWebdavVersion"
                    >
                      下载并校验
                    </el-button>
                    <el-button :disabled="webdavLoading" data-d1="backup-webdav-versions-close" @click="closeWebdavView">
                      关闭
                    </el-button>
                  </div>
                </div>

                <div v-else class="preview" data-d1="backup-webdav-summary">
                  <p v-if="webdavConfigured">
                    已配置：{{ webdavConfig?.url }}（用户 {{ webdavConfig?.username }}）
                  </p>
                  <p v-else-if="webdavPasswordUnavailable" class="muted">
                    本机保存的 WebDAV 密码不可用（可能来自其他 Windows 用户或电脑），请重新填写。
                  </p>
                  <p v-else-if="!webdavAvailable" class="muted">
                    本机维护服务未提供 WebDAV；仍可使用本地备份与恢复。
                  </p>
                  <p v-else class="muted">尚未配置 WebDAV。配置后可备份到远端或从远端恢复。</p>
                  <div class="actions">
                    <el-button
                      :disabled="props.frozen || webdavLoading"
                      data-d1="backup-webdav-configure"
                      @click="openWebdavConfig"
                    >
                      {{ webdavConfigured ? '修改 WebDAV 配置' : '配置 WebDAV' }}
                    </el-button>
                    <el-button
                      v-if="showWebdavRestoreSection"
                      :disabled="!canOpenWebdavVersions || webdavLoading"
                      data-d1="backup-webdav-list"
                      @click="openWebdavVersions"
                    >
                      从 WebDAV 恢复
                    </el-button>
                  </div>
                </div>
              </div>
            </template>
            <div
              v-if="showScheduleSection && props.mode === 'settings'"

              class="kgm-sheet"
              data-d1="backup-schedule-config"
            >
              <div class="kgm-sheet-header" data-d1="backup-schedule-header">自动备份计划</div>
              <p class="muted sheet-note">
                计划默认未启用。每次自动备份都创建完整备份，不再新增增量备份。
                应用打开时按本地时间检查，错过多个时段下次只补一次。原有完整和增量备份不会被删除，
                仍可在“从本地恢复”或“从 WebDAV 恢复”中识别并恢复；旧备份链缺少前序版本时会明确提示。
                口令沿用本机受保护存储。
              </p>
              <p v-if="!scheduleAvailable" class="muted" data-d1="backup-schedule-unavailable">
                本机维护服务尚未提供自动备份计划；手动完整备份与恢复仍可使用。
              </p>
              <div v-else class="preview" data-d1="backup-schedule">
                <el-alert
                  v-if="scheduleLegacyNextcloud"
                  type="warning"
                  :closable="false"
                  data-d1="backup-schedule-legacy-nextcloud"
                  title="原自动备份计划的目标是 Nextcloud"
                  description="原计划的启用状态、频率、加密方式、目的地与凭据保持不变，后续运行会创建完整备份。如需切换，请选择本地文件夹或 WebDAV 后保存。"
                />
                <el-alert v-if="scheduleError" type="error" :closable="false" :title="scheduleError" data-d1="backup-schedule-error" />
                <el-alert v-if="scheduleNotice" type="success" :closable="false" :title="scheduleNotice" data-d1="backup-schedule-notice" />
                <div class="webdav-field">
                  <span class="muted">启用自动备份</span>
                  <el-switch v-model="scheduleEnabled" :disabled="props.frozen || scheduleLoading" data-d1="backup-schedule-enabled" />
                </div>
                <div class="webdav-field">
                  <span class="muted">目标</span>
                  <el-radio-group v-model="scheduleDestination" :disabled="props.frozen || scheduleLoading" data-d1="backup-schedule-destination">
                    <el-radio value="local">本地文件夹</el-radio>
                    <el-radio value="webdav">WebDAV</el-radio>
                  </el-radio-group>
                </div>
                <div v-if="scheduleDestination === 'local'" class="webdav-field">
                  <span class="muted">本地文件夹</span>
                  <p class="muted" data-d1="backup-schedule-folder">{{ scheduleFolderDisplay || '尚未选择' }}</p>
                  <el-button :disabled="props.frozen || scheduleLoading" data-d1="backup-schedule-choose-folder" @click="chooseScheduleFolder">
                    选择文件夹
                  </el-button>
                </div>
                <div class="webdav-field">
                  <span class="muted">本地时间（HH:MM）</span>
                  <el-input v-model="scheduleTime" maxlength="5" :disabled="props.frozen || scheduleLoading" data-d1="backup-schedule-time" />
                </div>
                <div class="webdav-field">
                  <span class="muted">间隔（小时）</span>
                  <el-input v-model.number="scheduleIntervalHours" type="number" :disabled="props.frozen || scheduleLoading" data-d1="backup-schedule-interval" />
                </div>
                <div class="webdav-field">
                  <span class="muted">加密方式</span>
                  <el-radio-group
                    :model-value="scheduleEncrypted ? 'password' : 'plaintext'"
                    :disabled="props.frozen || scheduleLoading"
                    data-d1="backup-schedule-encryption"
                    @update:model-value="onScheduleMode"
                  >
                    <el-radio value="password">密码加密</el-radio>
                    <el-radio value="plaintext">明文（含可读业务与照片）</el-radio>
                  </el-radio-group>
                </div>
                <el-checkbox
                  v-if="scheduleEncrypted"
                  v-model="scheduleIncludeAiConfig"
                  :disabled="props.frozen || scheduleLoading"
                  data-d1="backup-schedule-include-ai"
                >
                  同时备份 AI 配置和密钥（仅加密计划；恢复时使用本计划的备份密码）
                </el-checkbox>
                <p v-if="scheduleEncrypted && scheduleIncludeAiConfig" class="muted">
                  AI 密钥只会封存在加密计划包中，使用本计划的备份密码（不是 WebDAV 登录密码），
                  不会写入明文备份、界面或日志。
                </p>
                <el-input
                  v-if="scheduleEncrypted"
                  v-model="schedulePassword"
                  type="password"
                  autocomplete="new-password"
                  :disabled="props.frozen || scheduleLoading"
                  data-d1="backup-schedule-password"
                  placeholder="留空表示沿用已保存口令"
                />
                <el-checkbox
                  v-if="!scheduleEncrypted"
                  v-model="schedulePlaintextAck"
                  :disabled="props.frozen || scheduleLoading"
                  data-d1="backup-schedule-plaintext-ack"
                >
                  我了解明文备份包含可读业务和照片
                </el-checkbox>
                <p v-if="schedule?.last_success" class="muted" data-d1="backup-schedule-last-success">
                  最近成功：{{ formatBackupDisplayDate(schedule.last_success) }}
                </p>
                <p v-if="schedule?.last_error" class="muted" data-d1="backup-schedule-last-error">
                  最近失败：{{ schedule.last_error }}
                </p>
                <div class="actions">
                  <el-button
                    type="primary"
                    :loading="scheduleSaving"
                    :disabled="props.frozen || scheduleLoading || scheduleDestination === ''"
                    data-d1="backup-schedule-save"
                    @click="saveSchedule"
                  >
                    保存自动备份计划
                  </el-button>
                </div>
              </div>
            </div>
          </template>

          <div v-else-if="phase === 'selecting'" class="kgm-sheet">
            <div class="kgm-sheet-header">选择本地位置</div>
            <p class="sheet-note">{{ progressText }}</p>
          </div>

          <div v-else-if="phase === 'password'" class="kgm-sheet">
            <div class="kgm-sheet-header">
              {{
                kind === 'backup'
                  ? backupTargetKind === 'webdav'
                    ? 'WebDAV 备份密码与加密方式'
                    : '备份密码'
                  : '输入备份密码'
              }}
            </div>
            <p v-if="kind === 'backup' && backupTargetKind === 'webdav'" class="muted sheet-note">
              远端备份可选择密码加密或不加密；不加密的远端文件包含可读业务和照片。
              密码丢失后无法从该加密备份恢复。
            </p>
            <p v-else-if="kind === 'backup'" class="muted sheet-note">
              请选择本次备份是否使用密码。密码丢失后无法找回；不加密文件包含可读业务和照片。
            </p>
            <p v-else class="muted sheet-note" data-d1="backup-restore-password-hint">
              该备份使用密码加密，请输入创建备份时使用的密码；密码仅用于本次校验，提交或取消后会清除，不会保存。
            </p>
            <p v-if="kind === 'backup' && passwordChoice === null" class="muted sheet-note" data-d1="backup-password-choose">
              请选择是否使用密码加密。
            </p>
          </div>

          <div
            v-else-if="phase === 'creating' || phase === 'verifying' || phase === 'downloading' || phase === 'waiting' || phase === 'protection' || phase === 'switching' || phase === 'reopening'"
            class="kgm-sheet"
          >
            <div class="kgm-sheet-header">{{ title }}</div>
            <p class="sheet-note">{{ progressText }}</p>
            <el-progress
              v-if="progressPercentValue !== null"
              :percentage="progressPercentValue"
              :stroke-width="10"
            />
            <p v-if="pendingRequestId" class="muted sheet-note" data-d1="backup-pending-start">
              结果待核对；将按同一请求查询，不会重复发起操作。
            </p>
            <p v-if="startUnconfirmed" class="muted sheet-note">尚未确认开始结果，请继续查询。</p>
            <el-alert
              v-if="protection"
              type="info"
              :closable="false"
              data-d1="backup-protection-location"
              :title="kind === 'restore' ? '恢复前保护副本' : '备份文件'"
              :description="protection.displayText"
            />
            <el-alert
              v-if="kind === 'restore' && switchBoundaryText"
              type="warning"
              :closable="false"
              data-d1="backup-switch-boundary"
              title="恢复边界说明"
              :description="switchBoundaryText"
            />
            <p v-if="cancelRequested" class="muted sheet-note" data-d1="backup-cancel-requested">
              已请求取消；若已进入完成阶段，将等待真实终态，不报假取消。
            </p>
          </div>

          <div v-else-if="phase === 'preview' && preview" class="kgm-sheet">
            <div class="kgm-sheet-header">恢复预览（尚未替换）</div>
            <div class="preview" data-d1="backup-preview">
              <p data-d1="backup-preview-source"><strong>{{ previewSourceText }}</strong></p>
              <p>备份文件：{{ preview.displayName || '待核对' }}</p>
              <p class="muted" data-d1="backup-preview-created">
                生成时间：{{ previewDisplayCreatedAt }} · 应用版本：{{ preview.appVersion || '待核对' }} ·
                格式版本：{{ preview.formatVersion || '待核对' }} · 数据库版本：{{ preview.dbRevision || '待核对' }}
              </p>
              <p data-d1="backup-preview-scope">资料范围：{{ previewScopeText }}</p>
              <p data-d1="backup-preview-counts">
                日计划 {{ countLabel(preview.counts?.plans) }} ·
                观察记录 {{ countLabel(preview.counts?.observations) }} ·
                照片合计 {{ previewPhotoTotal === null ? '待核对' : previewPhotoTotal }}
                （观察照片 {{ previewCountString('photos') }} · 倾听照片 {{ previewCountString('listeningPhotos') }}）
              </p>
              <p data-d1="backup-preview-listening">
                倾听记录 {{ previewCountString('listeningRecords') }}
                <span v-if="preview.counts?.others !== undefined"> · 其他资料 {{ previewCountString('others') }}</span>
              </p>
              <p data-d1="backup-preview-current">
                当前档案（将替换）：{{ currentArchiveText }}
              </p>
              <p data-d1="backup-preview-diff">{{ previewDiffText }}</p>
              <p data-d1="backup-preview-classroom">{{ previewClassroomText }}</p>
              <p
                v-for="(line, index) in previewWarningLines"
                :key="index"
                class="muted"
                :data-d1="`backup-preview-warning-${index}`"
              >
                {{ line }}
              </p>
              <p data-d1="backup-preview-credential">凭据：{{ credentialLabel }}</p>
            </div>
            <el-alert
              v-if="previewUnsavedBlocked || props.workbenchUnsavedInput === true"
              type="warning"
              :closable="false"
              data-d1="backup-confirm-unsaved"
              title="还有输入未保存"
              description="请先保存或处理未保存输入，再确认恢复这份备份；先保存产生变化时旧预览会失效并需要重新校验。"
            />
            <el-alert
              type="warning"
              :closable="false"
              data-d1="backup-confirm-boundary"
              title="确认前请核对整组保护与不可取消边界"
              :description="confirmBoundaryText"
            />
            <el-checkbox
              v-model="confirmChecked"
              :disabled="props.frozen || previewUnsavedBlocked"
              data-d1="backup-confirm-check"
            >
              我了解将整组替换当前档案；恢复前会创建并核验完整保护副本且保留、不自动删除；进入切换后不可取消。
            </el-checkbox>
          </div>

          <div v-else-if="phase === 'completed'" class="kgm-sheet" data-d1="backup-completed" :data-restore-outcome="restoreOutcome">
            <el-result
              icon="success"
              :title="restoreCompletionTitle"
              :sub-title="restoreCompletionSubtitle"
            />
            <el-alert
              v-if="protection"
              type="info"
              :closable="false"
              data-d1="backup-protection-location-complete"
              :title="kind === 'restore' ? '恢复前保护副本' : '备份文件'"
              :description="protection.displayText"
            />
            <el-alert
              v-if="completionWarning"
              type="warning"
              :closable="false"
              data-d1="backup-completion-warning"
              title="部分附加项目未恢复"
              :description="completionWarning"
            />
          </div>

          <div v-else-if="phase === 'cancelled'" class="kgm-sheet">
            <el-alert
              type="info"
              :closable="false"
              data-d1="backup-cancelled"
              title="已取消，当前档案未更改"
            />
            <el-alert
              v-if="protection"
              type="info"
              :closable="false"
              data-d1="backup-protection-location-cancelled"
              :title="kind === 'restore' ? '恢复前保护副本' : '备份文件'"
              :description="protection.displayText"
            />
          </div>

          <div v-else-if="phase === 'error'" class="kgm-sheet" data-d1="backup-error-state" :data-restore-outcome="restoreOutcome">
            <p
              v-if="kind === 'restore' && restoreOutcome !== 'none' && restoreOutcome !== 'failed'"
              class="muted"
              data-d1="backup-restore-outcome"
            >
              {{ restoreOutcome === 'restored_pending' ? RESTORE_RECOVERED_PENDING_TITLE : '已恢复，重新打开失败' }}
            </p>
            <el-alert
              type="error"
              :closable="false"
              data-d1="backup-error"
              :title="errorTextValue"
              :description="errorDescriptionValue"
            />
            <el-alert
              v-if="protection"
              type="info"
              :closable="false"
              data-d1="backup-protection-location-error"
              :title="kind === 'restore' ? '恢复前保护副本' : '备份文件'"
              :description="protection.displayText"
            />
            <el-alert
              v-if="completionWarning"
              type="warning"
              :closable="false"
              data-d1="backup-completion-warning-error"
              title="部分附加项目未恢复"
              :description="completionWarning"
            />
          </div>

          <el-alert
            v-if="webdavPlaintextNotice"
            type="warning"
            :closable="false"
            data-d1="backup-webdav-plaintext-notice"
            :title="webdavPlaintextNotice"
          />
          <el-alert
            v-if="error && phase !== 'error' && phase !== 'password'"
            type="error"
            :closable="false"
            data-d1="backup-inline-error"
            :title="errorTextValue"
          />
          <el-alert
            v-if="error && phase === 'password'"
            type="error"
            :closable="false"
            data-d1="backup-password-error"
            :title="errorTextValue"
          />
        </div>

        <aside class="kgm-page-rail" aria-label="备份与恢复操作">
          <div class="kgm-rail-panel">
            <h3 class="kgm-rail-title">操作</h3>
            <template v-if="phase === 'idle'">
              <template v-if="showTransferSection">
              <el-button
                v-if="props.mode === 'settings' && showLocalBackupSection"
                type="primary"
                class="kgm-primary-action"
                :disabled="!canStartBackup"
                data-d1="backup-create"
                @click="chooseBackupTarget"
              >
                创建完整备份
              </el-button>
              <el-button
                v-if="showLocalRestoreSection"
                :type="props.mode === 'setup' || !showLocalBackupSection ? 'primary' : 'default'"
                :class="{ 'kgm-primary-action': props.mode === 'setup' || !showLocalBackupSection }"
                :disabled="!canStartRestore"
                data-d1="backup-restore"
                @click="chooseRestoreSource"
              >
                从本地备份恢复
              </el-button>
              <el-button
                v-if="props.mode === 'settings' && showWebdavBackupSection"
                type="success"
                :disabled="!canStartWebdavBackup"
                data-d1="backup-webdav-create"
                @click="openWebdavBackupChoice"
              >
                备份到 WebDAV
              </el-button>
              <el-button
                v-if="showWebdavRestoreSection"
                :type="!showLocalRestoreSection && !showLocalBackupSection ? 'primary' : 'default'"
                :disabled="!canOpenWebdavVersions"
                data-d1="backup-webdav-restore-entry"
                @click="openWebdavVersions"
              >
                从 WebDAV 恢复
              </el-button>
              </template>
              <p v-else class="muted" data-d1="backup-schedule-rail-note">
                自动备份计划在“自动备份”选项卡配置；每次运行创建完整备份，旧版本不会被删除。
              </p>
            </template>

            <template v-else-if="phase === 'selecting'">
              <el-button :disabled="props.frozen" data-d1="backup-selecting-cancel" @click="cancel">
                取消
              </el-button>
            </template>

            <template v-else-if="phase === 'password'">
              <div v-if="kind === 'backup'" class="rail-field">
                <span class="muted">密码方式</span>
                <el-radio-group
                  :model-value="passwordChoice"
                  :disabled="props.frozen"
                  data-d1="backup-password-mode"
                  @update:model-value="onPasswordMode"
                >
                  <el-radio value="password">使用密码加密</el-radio>
                  <el-radio value="plaintext">不加密（文件含可读业务与照片）</el-radio>
                </el-radio-group>
              </div>
              <p v-if="kind === 'backup' && backupTargetKind === 'webdav'" class="muted" data-d1="backup-webdav-target">
                将上传到 WebDAV；远端已有的版本不会被覆盖。
              </p>

              <el-input
                v-if="passwordRequired"
                v-model="password"
                type="password"
                autocomplete="new-password"
                :disabled="props.frozen"
                data-d1="backup-password"
                placeholder="请输入密码"
              />
              <el-checkbox
                v-if="kind === 'backup' && passwordChoice === 'plaintext'"
                v-model="plaintextAcknowledged"
                :disabled="props.frozen"
                data-d1="backup-plaintext-ack"
              >
                我了解明文备份包含可读业务和照片
              </el-checkbox>
              <el-checkbox
                v-if="kind === 'backup' && passwordChoice === 'password'"
                v-model="includeAiConfig"
                :disabled="props.frozen"
                data-d1="backup-include-ai"
              >
                同时备份 AI 配置和密钥（仅加密包，可用同一密码在新电脑恢复）
              </el-checkbox>
              <el-button
                type="primary"
                class="kgm-primary-action"
                :disabled="props.frozen || !canSubmitCredentials"
                data-d1="backup-password-submit"
                @click="submitCredentials"
              >
                {{ kind === 'backup' ? (backupTargetKind === 'webdav' ? '上传到 WebDAV' : '开始创建') : '校验备份' }}
              </el-button>
              <el-button :disabled="props.frozen" data-d1="backup-password-cancel" @click="cancel">
                取消
              </el-button>
            </template>

            <template v-else-if="phase === 'creating' || phase === 'verifying' || phase === 'downloading' || phase === 'waiting' || phase === 'protection' || phase === 'switching' || phase === 'reopening'">
              <el-button
                v-if="pendingRequestId || startUnconfirmed"
                :disabled="props.frozen"
                data-d1="backup-recheck"
                @click="recheck"
              >
                查询结果
              </el-button>
              <el-button
                :disabled="cancelButtonDisabled"
                data-d1="backup-cancel"
                @click="cancel"
              >
                取消
              </el-button>
            </template>

            <template v-else-if="phase === 'preview' && preview">
              <el-button
                type="primary"
                class="kgm-primary-action"
                :disabled="!canConfirmPreview"
                data-d1="backup-confirm-restore"
                @click="confirmRestoreAction"
              >
                {{ confirmButtonText }}
              </el-button>
              <el-button :disabled="props.frozen" data-d1="backup-preview-cancel" @click="cancel">
                取消
              </el-button>
            </template>

            <template v-else-if="phase === 'completed'">
              <el-button type="primary" class="kgm-primary-action" data-d1="backup-close" @click="close">
                关闭
              </el-button>
            </template>

            <template v-else-if="phase === 'cancelled'">
              <el-button data-d1="backup-cancelled-close" @click="close">关闭</el-button>
            </template>

            <template v-else-if="phase === 'error'">
              <el-button v-if="pendingRequestId || startUnconfirmed" :disabled="props.frozen" @click="recheck">
                查询结果
              </el-button>
              <el-button data-d1="backup-error-close" @click="close">关闭</el-button>
            </template>

            <template v-if="showTransferSection">
              <p class="muted">备份位置、密码、恢复预览和替换确认均按原流程；WebDAV 版本先下载到独立暂存再校验，本面板不会自动猜测未确认结果。</p>
              <p class="muted" data-d1="backup-target-summary">可备份到本机或已配置的 WebDAV 远端。从本机或 WebDAV 备份恢复时先校验再替换；旧版完整和增量备份仍可恢复。</p>
            </template>
          </div>
        </aside>
      </div>
    </div>
  </component>
</template>


<style scoped>
.backup-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
  max-width: 100%;
  box-sizing: border-box;
  overflow-wrap: anywhere;
  word-break: break-word;
}
.backup-panel :deep(.kgm-page-layout),
.backup-panel :deep(.kgm-page-main),
.backup-panel :deep(.kgm-page-rail),
.backup-panel :deep(.kgm-rail-panel),
.backup-panel :deep(.kgm-sheet) {
  min-width: 0;
  max-width: 100%;
  box-sizing: border-box;
}
.backup-panel :deep(.el-checkbox) {
  display: flex;
  align-items: flex-start;
  width: 100%;
  max-width: 100%;
  height: auto;
  min-height: 0;
  margin-right: 0;
  white-space: normal;
}
.backup-panel :deep(.el-checkbox__input) {
  flex: 0 0 auto;
  margin-top: 2px;
}
.backup-panel :deep(.el-checkbox__label) {
  display: inline-block;
  flex: 1 1 auto;
  min-width: 0;
  max-width: 100%;
  height: auto;
  white-space: normal;
  overflow-wrap: anywhere;
  word-break: break-word;
  line-height: 1.55;
  vertical-align: top;
}
.backup-panel :deep(.el-alert),
.backup-panel :deep(.el-result) {
  min-width: 0;
  max-width: 100%;
  height: auto;
  box-sizing: border-box;
}
.backup-panel :deep(.el-alert__title),
.backup-panel :deep(.el-alert__description),
.backup-panel :deep(.el-result__title),
.backup-panel :deep(.el-result__subtitle) {
  height: auto;
  white-space: normal;
  overflow-wrap: anywhere;
  word-break: break-word;
  line-height: 1.5;
}
.backup-panel :deep(.el-button) {
  max-width: 100%;
  height: auto;
  min-height: 32px;
  white-space: normal;
  overflow-wrap: anywhere;
  word-break: break-word;
  line-height: 1.4;
}
.sheet-note {
  margin: 0;
  padding: 0 18px 16px;
}
.rail-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.rail-field :deep(.el-radio-group) {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 4px;
}
.webdav-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-bottom: 10px;
}
.actions {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
}
.muted {
  color: var(--kgm-muted);
  font-size: 0.9rem;
  white-space: pre-wrap;
}
.preview {
  padding: 10px 12px;
  border: 1px solid var(--kgm-border);
  border-radius: 6px;
  width: 100%;
  min-width: 0;
  max-width: 100%;
  box-sizing: border-box;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: break-word;
}
.preview p {
  margin: 4px 0;
}
/* Embedded Settings layout: no second framed sidebar, and one column when
   the window is narrow. The operation status stays above the sections. */
.backup-panel-embedded .kgm-page-layout {
  grid-template-columns: minmax(0, 1fr) 220px;
  gap: 12px;
  width: 100%;
}
.backup-panel-embedded .kgm-page-main,
.backup-panel-embedded .kgm-page-rail,
.backup-panel-embedded .preview {
  min-width: 0;
  max-width: 100%;
}
.backup-panel-embedded .kgm-rail-panel {
  padding: 0;
  border: 0;
  background: transparent;
}
.backup-panel-embedded .preview {
  padding: 6px 16px 10px;
  border: 0;
}
@media (max-width: 1280px) {
  .backup-panel-embedded .kgm-page-layout {
    grid-template-columns: minmax(0, 1fr);
  }
  .backup-panel-embedded .kgm-page-rail {
    width: 100%;
    max-width: 100%;
  }
  .backup-panel-embedded .kgm-page-rail {
    position: static;
    order: -1;
  }
  .backup-panel-embedded .kgm-rail-panel {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
    align-items: start;
    gap: 8px;
  }
  .backup-panel-embedded .kgm-rail-title,
  .backup-panel-embedded .kgm-rail-panel > p {
    grid-column: 1 / -1;
  }
}
</style>
