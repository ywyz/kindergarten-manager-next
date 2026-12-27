<script setup lang="ts">
/**
 * D1 application shell: host bootstrap, context load, view routing, the
 * unified leave coordinator and the close handshake (spec §11.3).
 *
 * The session token lives in the client module only. All leave actions
 * (close / switch date / switch term / back to calendar / settings) go
 * through one coordinator; a failed or conflicted save keeps the page.
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { apiGet, ApiError, apiPatch, apiPost, setSessionToken } from './client'
import { todoStore } from './todos'
import { createTodoSyncRunner } from './todoSyncRunner'
import { createTodoSyncStore, rememberWorkbenchSyncStatus } from './todoSync'
import { desktopPreferences } from './desktopPreferences'
import { createEditorAutoSave } from './editorAutoSave'
import { useGarden } from './webRecoveryStore'
import { dailyLabels, validDay, type LocalDaily } from './personalDaily'
import { materialMessages, modeLabel, useRegistration, type Choice as CopyChoice, type CopyInfo } from './protectedCopy'
import {
  BRIDGE_PROTOCOL,
  completeCloseWithFallback,
  confirmCurrentCloseRequest,
  createBackupRestoreHost,
  isBootstrapApiReady,
  registerPageHandlers,
  waitForApi,
  type CloseAuthority,
  type HostApi,
} from './bridge'
import {
  isWebRuntime,
  lookupWebPendingOperation,
  listRecoveryRecordRaws,
  newRecoveryRecordId,
  readWebSession,
  readRecoveryRecordState,
  removeRecoveryEnvelope,
  runtimeHost,
  sealRecoveryPayload,
  openRecoveryEnvelope,
  readRecoveryEnvelopeState,
  recoveryEnvelopeKey,
  submitWebPendingOperation,
  validWebOpNo,
  verifyRecoveryEnvelope,
  webDomainKey,
  writeRecoveryEnvelope,
  sha256Hex,
  WEB_CAPABILITIES,
  type WebIdentity,
  type WebOpSubmission,
  type WebRecoveryEnvelope,
  type WebRecoveryGrant,
  type WebRecoveryPayload,
  type WebSessionResult,
} from './runtime'
import {
  LeaveCoordinator,
  type BlockingDraft,
  type SettingsDraftTarget,
  type SettingsDraftTargetKind,
  type LeaveEditor,
  type SaveOutcome,
} from './leave'
import { effectiveInstallFailure, isUpdateBusy, type UpdateChannel, type UpdateStatus } from './update'
import type { AiTaskList, LocalContext } from './types'
import type { ObservationListItem } from './observation'
import { isLiveTask } from './ai'
import {
  applyThemeMode,
  createThemeController,
  type AppearanceDTO,
  type AppearancePatch,
  type ThemeMode,
  type ThemeStatus,
} from './theme'
import ThemeToggle from './components/ThemeToggle.vue'
import SetupView from './views/SetupView.vue'
import SetupServicesStep from './views/SetupServicesStep.vue'
import GuidanceOverlay from './views/GuidanceOverlay.vue'
import WorkbenchView from './views/WorkbenchView.vue'
import EditorView from './views/EditorView.vue'
import ObservationsView from './views/ObservationsView.vue'
import ObservationEditorView from './views/ObservationEditorView.vue'
import SettingsView from './views/SettingsView.vue'
import UpdatePanel from './views/UpdatePanel.vue'
import BackupRestorePanel from './views/BackupRestorePanel.vue'
import WeeklyPlansView from './views/WeeklyPlansView.vue'
import WeeklyPlanEditorView from './views/WeeklyPlanEditorView.vue'
import ListeningRecordsView from './views/ListeningRecordsView.vue'
import ListeningEditorView from './views/ListeningEditorView.vue'
import CurriculumPlansView from './views/CurriculumPlansView.vue'
import CurriculumEditorView from './views/CurriculumEditorView.vue'
import type { CurriculumContent } from './curriculum'
import { createWeeklyApi, projectWeeklyError } from './weekly'

type View =
  | { name: 'setup' }
  | { name: 'workbench'; panel?: 'home' | 'todos' | 'daily' }
  | {
      name: 'editor'
      planDate: string
      mode: 'open' | 'create'
      planId?: string
      fromTermId?: string
    }
  | { name: 'observations' }
  | { name: 'observation-editor'; observationId: string }
  | { name: 'weekly-plans' }
  | { name: 'weekly-editor'; planId: string }
  | { name: 'listening-records'; termId?: string }
  | { name: 'listening-editor'; recordId: string }
  | { name: 'curriculum-plans' }
  | {
      name: 'curriculum-editor'
      recordId: string
      isNew: boolean
      defaults?: CurriculumContent
    }
  | { name: 'settings'; section?: 'collaboration' | 'feedback'; focusPrompt?: string }

let pageTicket = ''
const bootState = ref<'connecting' | 'uninitialized' | 'ready' | 'error'>(
  'connecting',
)
const bootError = ref('')
// --- P2a explicit web runtime: limited synthetic identity workbench ---------
const webRuntime = isWebRuntime()
type WebUiState = 'connecting' | 'ready' | 'unauthenticated' | 'rejected' | 'revoked' | 'unknown' | 'invalid' | 'expired' | 'locked'
const webState = ref<WebUiState>('connecting')
const webErrorCode = ref('')
const webIdentity = ref<WebIdentity | null>(null)
const webDraft = ref('')
/** The one host instance captured by this page realm; never a later global. */
const pageHost = ref<HostApi | null>(null)
const context = ref<LocalContext | null>(null)
/**
 * The Windows setup offers one optional component ("Nextcloud 文件备份与待办同步",
 * unchecked on a fresh install).  Its registration is read from the install
 * root, so an ordinary ZIP update keeps the teacher's choice.  When it is not
 * installed, every Nextcloud surface (file backup target, CalDAV todo sync,
 * status/probes and the background runner) is hidden and left unstarted; local
 * todos, schedule and data keep working normally.
 */
const nextcloudInstalled = ref(false)
const view = ref<View>({ name: 'workbench', panel: 'home' })
const guidanceView = computed(() => {
  if (bootState.value === 'connecting' || bootState.value === 'error') return ''
  if (bootState.value === 'uninitialized') return 'setup'
  if (view.value.name === 'settings' && view.value.section === 'collaboration') {
    return 'settings-collaboration'
  }
  return view.value.name
})
const guidanceSubview = computed(() =>
  view.value.name === 'workbench' ? (view.value.panel ?? 'home') : '')

/** Stable left-page navigation target for child editors' Teleport. */
const PAGE_NAVIGATION_TARGET = '#d1-page-navigation'
type DailyCalendarReturnState = {
  month: string
  termFilter: string | null
  dailyView: 'calendar' | 'saved'
}
let dailyCalendarReturn: DailyCalendarReturnState | null = null
/** The mounted workbench; its local todo editor joins the leave/close guard. */
const workbenchRef = ref<{
  reload?: () => Promise<void>
  blockingDraft?: () => BlockingDraft | null
  captureDailyCalendarState?: () => DailyCalendarReturnState
  restoreDailyCalendarState?: (value: DailyCalendarReturnState | null) => void
} | null>(null)
/** Close-specific freeze: input stops before the allow leaves the page. */
const closeLocked = ref(false)
/** The finally allowed closing: never unlocked by late notifications. */
const closeFinalAllowed = ref(false)
/** The settings draft guard (unconfirmed preview/edit). */
const settingsDraftActive = ref(false)
const settingsDraftTargets = ref<SettingsDraftTarget[]>([])
/** The mounted settings page; its exposed methods are the only bridge. */
const settingsViewRef = ref<{
  draftTargets?: () => SettingsDraftTarget[]
  focusTarget?: (target: SettingsDraftTarget) => void
  confirmEditor?: () => void
  editorState?: () => { open: boolean; dirty: boolean; stale: boolean }
} | null>(null)
/** Latest structured blocked-draft notice, with direct per-target actions. */
const blockedDraftNotice = ref<BlockingDraft | null>(null)
/** B2 maintenance panel: independent from pageBusy/close lock. */
const maintenanceHost = createBackupRestoreHost()
const maintenanceOpen = ref(false)
const setupReplayOpen = ref(false)
const setupReplayBusy = ref(false)
/** Display-only restore completion/protection text from the new host. */
const maintenanceNotice = ref('')
const maintenanceBusy = ref(false)
const maintenanceBlocking = ref(false)
const maintenanceLocked = computed(
  () => maintenanceBusy.value || maintenanceBlocking.value,
)
const maintenanceMode = computed<'setup' | 'settings'>(() =>
  bootState.value === 'uninitialized' ? 'setup' : 'settings',
)
/** Settings mirrors the visible backup section so the panel stays short. */
const backupPanelView = ref<
  'webdav-backup' | 'local-backup' | 'local-restore' | 'webdav-restore' | 'schedule'
>('webdav-backup')
/** Page-level auto-save and optional Nextcloud todo sync runners. */
const todoSyncRunnerStore = createTodoSyncStore()
let autoSaveRunner: ReturnType<typeof createEditorAutoSave> | null = null
let todoSyncRunner: ReturnType<typeof createTodoSyncRunner> | null = null

const setupGuideSeen = ref(false)
const setupGuideReady = ref(false)
const setupServicesSeen = ref(false)

const guideAutoReady = computed(() =>
  context.value?.profile ? desktopPreferences.ready.value : setupGuideReady.value,
)
const guideAutoShow = computed(() =>
  context.value?.profile
    ? desktopPreferences.state.firstRunGuideSeen !== true
    : setupGuideSeen.value !== true,
)

async function markGuideSeen(): Promise<void> {
  if (context.value?.profile) {
    if (desktopPreferences.state.firstRunGuideSeen) return
    await desktopPreferences.update({ firstRunGuideSeen: true })
    return
  }
  if (setupGuideSeen.value) return
  setupGuideSeen.value = true
  try {
    await pageHost.value?.set_ui_state?.({ setup_guide_seen: true })
  } catch {
    // The first-run screen remains usable; the next display retries the flag.
  }
}

async function markSetupServicesSeen(): Promise<void> {
  if (setupServicesSeen.value) return
  setupServicesSeen.value = true
  try {
    await pageHost.value?.set_ui_state?.({ setup_services_seen: true })
  } catch {
    // The wizard remains usable; a failed marker retries on the next launch.
  }
}

function openFeedback(): void {
  openSettingsView('feedback')
}

function onSetupReplayBeforeClose(done: () => void): void {
  if (setupReplayBusy.value) {
    ElMessage.warning('设置正在保存：请等待结果或失败后再关闭')
    return
  }
  done()
}

/**
 * Appearance lifecycle. The profile epoch changes only on a new profile or a
 * restore/profile replacement; repeated context updates in the same epoch
 * keep the first-page last choice and never re-apply an old queued write.
 */
const profileEpoch = ref(0)
let activeProfileId: string | null = null
const themeController = createThemeController({
  api: {
    get: () => apiGet<AppearanceDTO>('/api/local/appearance'),
    patch: (body: AppearancePatch) =>
      apiPatch<AppearanceDTO>('/api/local/appearance', body),
  },
  apply: (mode) => applyThemeMode(document.documentElement, mode),
  notify: (status: ThemeStatus) => {
    if (status === 'unsaved') {
      ElMessage.warning('主题选择未保存，请重试')
    } else if (status === 'conflict') {
      ElMessage.warning('主题选择已被其他操作更新，已读取最新选择')
    } else if (status === 'unknown') {
      ElMessage.warning('主题偏好读取失败，请重试')
    }
  },
})
const themeMode = computed<ThemeMode>(() => themeController.mode.value)
const themeStatus = computed<ThemeStatus>(() => themeController.status.value)
const themeDisabled = computed(
  () => bootState.value === 'connecting' || bootState.value === 'error',
)

function initializeTheme(next: LocalContext): void {
  const nextProfileId = next.profile?.id ?? null
  if (activeProfileId !== null && nextProfileId !== activeProfileId) {
    profileEpoch.value += 1
  }
  activeProfileId = nextProfileId
  void themeController.initialize({
    context: next.status === 'ready' ? 'ready' : 'uninitialized',
    profileEpoch: profileEpoch.value,
  })
}

function resetTheme(reason: 'restore' | 'profile-replace' | 'retire'): void {
  activeProfileId = null
  profileEpoch.value += 1
  themeController.reset({ reason, profileEpoch: profileEpoch.value })
}
/** Native Word save in flight (the close request must wait for it). */
const exportBusy = ref(false)
/** Observation page writes (create/import/adopt/restore/AI submit). */
const observationsBusy = ref(false)
const observationsPreselect = ref<ObservationListItem | null>(null)
const editorBusy = ref(false)
function setEditorBusy(value: boolean): void {
  // A late watcher from an unmounted editor must never mark the next page
  // busy. The current view is the page identity for this handoff.
  if (view.value.name !== 'observation-editor') return
  editorBusy.value = value
}
/** Weekly list create/unknown barrier; only the mounted list may set it. */
const weeklyListBusy = ref(false)
const weeklyCreatePreset = ref<{ termId: string; anchor: string; nonce: number } | null>(null)
/** Weekly editor write/unknown barrier, accepted only for the current bridge. */
const weeklyEditorBusy = ref(false)
const weeklyEditorRef = ref<{ resetForContext: () => void } | null>(null)
let weeklyBridge: LeaveEditor | null = null
let weeklyBridgePlanId: string | null = null
/** Listening list create/unknown barrier; only the mounted list may set it. */
const listeningListBusy = ref(false)
const listeningTermId = ref<string | undefined>(undefined)
const listeningListRef = ref<{ resetForContext: () => void } | null>(null)
let listeningListBridge: LeaveEditor | null = null
let listeningListOwner: string | null = null
/** Listening editor write/unknown barrier, accepted only for its owner. */
const listeningEditorBusy = ref(false)
const listeningEditorRef = ref<{ resetForContext: () => void } | null>(null)
let listeningEditorBridge: LeaveEditor | null = null
let listeningEditorOwner: string | null = null
/** Curriculum editor save/preview/export barrier, accepted only for its owner. */
const curriculumEditorBusy = ref(false)
const curriculumEditorRef = ref<{ resetForContext: () => void } | null>(null)
let curriculumEditorBridge: LeaveEditor | null = null
let curriculumEditorOwner: string | null = null
const workbenchBusy = computed(() => todoStore.busy.value)
type CopyVersion = {
  local_version: number; body: string; op_no: string; baseline: number
  status: 'pending' | 'unknown' | 'failed' | 'conflict' | 'confirmed'
  remote_body: string | null; remote_version: number | null
}
type CopySession = CopyInfo & {
  personal_schema?: 1
  personal_view?: LocalDaily
  ticket: string; identity: { teacher: string; profile_id: string; date: string
    site: string; kindergarten: string; class_id: string; device: string }
  versions: CopyVersion[]; expires_at: number; baseline: number
}
const copyEnabled = ref(false)
const copySite = ref<string | null>(null)
const copyOnline = ref(true)
const storeServer = ref(true)
const uploadChoice = ref<'auto' | 'manual' | ''>('')
const reviewMode = ref<CopyChoice | null>(null)
const registration = useRegistration(webRuntime)
const enroll = registration.form
const copyRescue = ref(false)
let retryRescue: (() => Promise<void>) | undefined
let copyPoll: ReturnType<typeof setInterval> | undefined
let verifyingCopy = false
let pollPeriod = 0
const copySession = ref<CopySession | null>(null)
const copyBusy = ref(false)
const copyEnding = ref(false)
const copyBody = ref('')
const copyTeacher = ref('')
const copyPassword = ref('')
const copyNotice = ref('')
const copyLast = computed(() => copySession.value?.versions.slice(-1)[0])
const copyDirty = computed(() => !!copySession.value &&
  copyBody.value !== (copySession.value.body ?? copyLast.value?.body ?? ''))
const changingMode = computed(() => {
  const mode = copySession.value?.mode
  return !!mode && mode !== 'unset' && mode !== (storeServer.value ? uploadChoice.value : 'local')
})
const copyNext = computed(() => copySession.value?.versions.find(v => v.status !== 'confirmed'))
const copyLabels = { pending: '本机已保存，待手动上传', unknown: '结果未知，仅可查原号',
  conflict: '冲突，已保留双方版本', failed: '上传失败，已保留本机版本', confirmed: '已核对服务器正文' }
let copyEpoch = 0
let copyExpiry: ReturnType<typeof setTimeout> | undefined
let copyProtection: ReturnType<typeof setTimeout> | undefined
let staged = Promise.resolve()
const personalDate = ref('')
const personalView = ref<LocalDaily | null>(null)
const personalText = ref('')
const personalNotice = ref('')
const personalDirty = ref(false)
let inputSerial = 0
function resetPersonal() {
  inputSerial++
  personalDate.value = personalText.value = personalNotice.value = ''
  personalView.value = null
  personalDirty.value = false
}
function personalInput(v: LocalDaily) {
  return { date: v.date, baseline: v.baseline, plan_id: v.plan_id, body: personalText.value }
}
function stagePersonal() {
  const c = copySession.value, v = personalView.value
  if (!c || !v || c.personal_schema !== 1 || v.date !== personalDate.value) return
  personalDirty.value = true
  const serial = ++inputSerial, epoch = copyEpoch
  const data = { ...personalInput(v), ticket: c.ticket, revision: c.revision }
  personalNotice.value = '正在保护输入，请勿关闭'
  staged = staged.then(async () => {
    if (epoch !== copyEpoch || !checkCopyTime()) return
    try {
      const answer = await apiPost<LocalDaily>('/api/protected-copy/personal-stage', data)
      if (epoch !== copyEpoch || !checkCopyTime() || serial !== inputSerial) return
      if (answer.ticket !== c.ticket || answer.date !== v.date || answer.revision !== c.revision ||
          answer.expires_at !== c.expires_at || !(answer.verify_due_at > Date.now()) ||
          !answer.draft || answer.body !== data.body) {
        personalNotice.value = '暂存未确认，请勿关闭'
        return
      }
      personalView.value = answer
      personalDirty.value = false
      personalNotice.value = '本机已保护输入，尚未保存为版本'
    } catch (error) {
      if (epoch !== copyEpoch) return
      if (error instanceof ApiError && [401, 403].includes(error.status)) lockCopy('副本授权已失效')
      else personalNotice.value = '保护失败，请检查磁盘空间并重试，勿关闭'
    }
  })
}
async function personalAction(action: 'read' | 'pull' | 'save' | 'lookup' | 'upload') {
  const c = copySession.value, day = personalDate.value
  if (!c || c.personal_schema !== 1 || copyBusy.value || closeLocked.value || closeFinalAllowed.value ||
      reviewMode.value || changingMode.value || !checkCopyTime()) return
  if (!validDay(day) || day === c.identity.date) { personalNotice.value = '请选择原工作日以外的有效日期'; return }
  const epoch = copyEpoch
  copyBusy.value = true
  try {
    await staged
    if (epoch !== copyEpoch || !checkCopyTime() || (personalDirty.value && action !== 'save')) return
    const v = personalView.value
    if (action !== 'read' && action !== 'pull' && (!v || v.date !== day)) return
    const data = { ticket: c.ticket, revision: c.revision, date: day,
      ...(action === 'save' && v ? personalInput(v) : {}), ...(action === 'upload' ? { op_no: v?.op_no } : {}) }
    const answer = await apiPost<LocalDaily>('/api/protected-copy/personal-' + action, data)
    if (epoch !== copyEpoch || !checkCopyTime()) return
    if (answer.ticket !== c.ticket || answer.date !== day || answer.expires_at !== c.expires_at ||
        answer.revision !== c.revision || !(answer.verify_due_at > Date.now())) {
      lockCopy('授权已变化，请重验')
      return
    }
    c.offline = answer.offline
    c.verified_at = answer.verified_at
    c.verify_due_at = answer.verify_due_at
    scheduleCopy(c)
    personalView.value = answer
    personalText.value = answer.body
    personalDirty.value = false
    personalNotice.value = answer.unresolved ? '原号尚未确认，不会重发' : answer.offline ? '离线，仅显示本机状态' :
      answer.more ? '尚有下一页，请继续取回' : ''
  } catch (error) {
    if (epoch !== copyEpoch) return
    if (error instanceof ApiError && [401, 403].includes(error.status)) lockCopy('副本授权已失效')
    else personalNotice.value = error instanceof ApiError && error.status === 507 ? '磁盘写入失败，请保留输入并重试' :
      '操作未确认，请重读本机并核对原号'
  } finally { if (epoch === copyEpoch) copyBusy.value = false }
}
function inputParams(c: CopySession) {
  return { ticket: c.ticket, expected: c.versions.at(-1)?.local_version ?? 0,
    baseline: c.baseline, body: copyBody.value }
}
function stageCopy() {
  const c = copySession.value
  if (!c?.ready || copySite.value === null || !checkCopyTime()) return
  const n = copyEpoch
  const params = inputParams(c)
  staged = staged.then(async () => {
    if (n !== copyEpoch) return
    try { await apiPost('/api/protected-copy/stage', params) }
    catch (e) {
      if (n !== copyEpoch) return
      if (e instanceof ApiError && [401, 403].includes(e.status)) lockCopy('副本授权已失效')
      else copyNotice.value = e instanceof ApiError && e.status === 507
        ? '磁盘写入失败，请保留输入，检查空间后重试' : '输入保护未确认，请保留本页并保存'
    }
  })
}
function restoreChoice(mode: CopyInfo['mode']) {
  storeServer.value = mode !== 'local'
  uploadChoice.value = mode === 'auto' || mode === 'manual' ? mode : ''
  reviewMode.value = null
}
function previewChoice() {
  if (copyBusy.value || copyDirty.value || !copySession.value) return
  reviewMode.value = storeServer.value ? uploadChoice.value || null : 'local'
}
const catalog = computed(() => copySession.value?.materials)
const materialNotice = ref('')
const preparing = ref(false)
function updateReceipt(c: CopySession, next: CopySession) {
  // A verification can settle a lost reply while a draft is being edited.
  // Keep the text in the editor, advance only the matching local journal.
  if (c.next_status !== 'unknown' || next.versions.length !== c.versions.length ||
      next.versions.some((v, i) => v.op_no !== c.versions[i].op_no)) return
  c.versions = next.versions
  c.next_status = next.next_status
  c.pending = next.pending
  c.baseline = next.baseline
}
function updateCatalog(c: CopySession, next: CopySession) {
  const old = c.materials
  const fresh = next.materials
  if (old?.opened && fresh && !fresh.opened && old.term_id === fresh.term_id &&
      old.manifest_id === fresh.manifest_id && fresh.items.some(i => i.key === old.opened?.key && i.status === 'ready')) {
    fresh.opened = old.opened
  }
  c.materials = fresh
  c.material_error = next.material_error
}
async function materialAction(action: 'catalog' | 'fetch' | 'prepare' | 'open-item', term = '', item = '', local = false) {
  const c = copySession.value
  if (!c?.materials_enabled || copyBusy.value || closeLocked.value || closeFinalAllowed.value ||
      reviewMode.value || changingMode.value || !checkCopyTime()) return
  const epoch = copyEpoch
  const manifest = action === 'catalog' ? '' : c.materials?.manifest_id
  materialNotice.value = ''
  copyBusy.value = true
  preparing.value = action === 'prepare'
  try {
    await staged
    do {
      if (epoch !== copyEpoch || !checkCopyTime()) return
      const before = c.materials?.done ?? 0
      const next = await apiPost<CopySession>('/api/protected-copy/' + action, {
        ticket: c.ticket, revision: c.revision, term_id: term, item, manifest_id: manifest,
        local_only: local, confirm: action === 'prepare',
      })
      if (epoch !== copyEpoch || !checkCopyTime()) return
      if (next.ticket !== c.ticket || next.expires_at !== c.expires_at || !(due(next) > Date.now()) ||
          next.revision !== c.revision || JSON.stringify(next.identity) !== JSON.stringify(c.identity)) {
        lockCopy('授权已变化，请重新登录')
        return
      }
      updateReceipt(c, next)
      c.offline = next.offline
      c.verified_at = next.verified_at
      c.verify_due_at = next.verify_due_at
      c.verify_interval_ms = next.verify_interval_ms
      c.materials = next.materials
      c.material_error = next.material_error
      scheduleCopy(c)
      if (next.material_error) {
        materialNotice.value = materialMessages[next.material_error]
        break
      }
      if (action === 'open-item' && !next.materials?.opened) materialNotice.value = '本机资料尚未就绪，请重试下载'
      if (!next.materials || next.materials.manifest_id !== manifest || next.materials.done <= before ||
          !next.materials.items.some(i => i.status === 'pending')) break
    } while (preparing.value)
  } catch (error) {
    if (epoch !== copyEpoch) return
    if (error instanceof ApiError && [401, 403].includes(error.status)) {
      lockCopy('无权访问或授权已失效，副本已锁定')
    } else materialNotice.value = error instanceof ApiError && error.status === 507 ? materialMessages.disk :
      '离线准备未完成，已保留已下载资料，请刷新清单重试'
  } finally {
    if (epoch === copyEpoch) {
      copyBusy.value = false
      preparing.value = false
    }
  }
}
function due(c: CopySession) {
  return Math.min(c.verify_due_at ?? c.expires_at, c.expires_at)
}
function checkCopyTime() {
  const c = copySession.value
  if (!c || due(c) > Date.now()) return true
  lockCopy('授权已到期，未传版本保留在原档案，请联网重新核验')
  return false
}
function scheduleCopy(c: CopySession) {
  clearTimeout(copyExpiry)
  clearTimeout(copyProtection)
  const n = copyEpoch
  const remaining = due(c) - Date.now()
  if (!checkCopyTime()) return
  if (c.mode) {
    const period = Math.min(3000, Math.max(100, Math.floor((c.verify_interval_ms ?? 6000) / 2)))
    if (!copyPoll || period !== pollPeriod) {
      clearInterval(copyPoll)
      pollPeriod = period
      copyPoll = setInterval(pollCopy, period)
    }
  }
  // Short rolling grants must not put the editor into permanent early shutdown.
  // Input is staged on every edit, with a write-only rescue at the boundary.
  if (!c.verify_interval_ms) copyProtection = setTimeout(() => {
    if (n !== copyEpoch || !checkCopyTime()) return
    copyEnding.value = true
    if (copyDirty.value) void copyAction('save')
  }, Math.max(0, remaining - 3000))
  copyExpiry = setTimeout(() => {
    if (n === copyEpoch && checkCopyTime() && copySession.value) scheduleCopy(copySession.value)
  }, Math.min(remaining, 2147483647))
}
function pollCopy() {
  if (!checkCopyTime()) return
  const c = copySession.value
  if (!c || copyBusy.value || verifyingCopy || copyEnding.value || closeLocked.value || closeFinalAllowed.value) return
  if (!copyDirty.value && !reviewMode.value && !changingMode.value && !c.offline) {
    void copyAction('sync')
    return
  }
  // A slow health check must not disable the editor or replace in-flight input.
  const n = copyEpoch
  verifyingCopy = true
  void apiPost<CopySession>('/api/protected-copy/verify', { ticket: c.ticket, revision: c.revision })
    .then(next => {
      if (n !== copyEpoch || c !== copySession.value) return
      if (!checkCopyTime()) return
      if (next.ticket !== c.ticket || next.expires_at !== c.expires_at || !(due(next) > Date.now()) ||
          JSON.stringify(next.identity) !== JSON.stringify(c.identity)) {
        lockCopy('授权已变化，请重新登录')
        return
      }
      if (copyBusy.value || (next.verified_at ?? 0) < (c.verified_at ?? 0)) return
      updateReceipt(c, next)
      c.offline = next.offline
      c.verified_at = next.verified_at
      c.verify_due_at = next.verify_due_at
      c.verify_interval_ms = next.verify_interval_ms
      updateCatalog(c, next)
      scheduleCopy(c)
      if (!next.offline && !copyDirty.value && !reviewMode.value && !changingMode.value) void copyAction('sync')
    }).catch(error => {
      if (n !== copyEpoch) return
      if (error instanceof ApiError && [401, 403].includes(error.status)) {
        lockCopy(error.code === 'PERSON_DISABLED' ? '账号已停用，副本已锁定' : '副本授权已失效')
      } else copyNotice.value = '核验未确认，已保留当前输入'
    }).finally(() => { if (n === copyEpoch) verifyingCopy = false })
}
function lockCopy(message: string) {
  const old = copySession.value
  if (old && ((old.ready && copyDirty.value) || personalDirty.value) && !copyRescue.value) {
    const input = { ...inputParams(old), ...(personalDirty.value && personalView.value ? {
      personal: personalInput(personalView.value), personal_only: !copyDirty.value,
    } : {}) }
    copyRescue.value = true
    retryRescue = async () => {
      try {
        await staged
        const result = await apiPost<{ protected: boolean }>('/api/protected-copy/rescue', input)
        if (result.protected) {
          copyRescue.value = false
          retryRescue = undefined
          copyNotice.value = message + '；未保存输入已隔离保留，请原账号重新核验'
        }
      } catch { copyNotice.value = '已锁定，输入保护未确认，请勿关闭，重试保护' }
    }
    void retryRescue()
  }
  ++copyEpoch
  resetPersonal()
  materialNotice.value = ''
  preparing.value = false
  verifyingCopy = false
  clearInterval(copyPoll)
  copyPoll = undefined
  restoreChoice('unset')
  clearTimeout(copyExpiry)
  clearTimeout(copyProtection)
  copySession.value = null
  copyEnding.value = false
  copyBody.value = copyPassword.value = ''
  copyBusy.value = false
  copyNotice.value = message
}
async function copyAction(action: 'login' | 'save' | 'upload' | 'lookup' | 'read' | 'logout' |
    'choose' | 'resume' | 'sync' | 'verify') {
  if (!copyEnabled.value || copyBusy.value || copyRescue.value || closeLocked.value || closeFinalAllowed.value) return
  if (personalDirty.value && ['logout', 'choose', 'login', 'resume'].includes(action)) return
  if (action !== 'save' && action !== 'read' && action !== 'verify' && copyDirty.value) {
    copyNotice.value = '先保存在线副本的本机版本，再继续'
    return
  }
  const epoch = copyEpoch
  const current = copySession.value
  const opening = action === 'login' || action === 'resume'
  if (opening === !!current || (action === 'choose' && !reviewMode.value)) return
  if (opening) registration.clear()
  else if (!checkCopyTime()) return
  const submittedBody = copyBody.value
  copyBusy.value = true
  const password = copyPassword.value
  copyPassword.value = ''
  const root = '/api/protected-copy/'
  try {
    if (current?.mode) await staged
    const params = opening
      ? { teacher: copyTeacher.value, password,
          page: (await apiGet<{page: string}>(root + 'entry')).page }
      : { ticket: current?.ticket, ...(action === 'save'
        ? { body: copyBody.value, expected: copyLast.value?.local_version ?? 0 } : {}),
          ...(current?.mode ? { revision: current.revision, baseline: current.baseline } : {}),
          ...(action === 'choose' ? { mode: reviewMode.value, pending: current?.pending,
            next_status: current?.next_status, confirm: true } : {}) }
    if (epoch !== copyEpoch || !checkCopyTime()) return
    const next = await apiPost<CopySession>(root + action, params)
    if (epoch !== copyEpoch) return
    if (action === 'logout') {
      copyTeacher.value = ''
      lockCopy('已退出并锁定原副本')
      return
    }
    if (!checkCopyTime()) return
    if ((current && (current.ticket !== next.ticket || current.expires_at !== next.expires_at ||
        JSON.stringify(current.identity) !== JSON.stringify(next.identity))) || !(due(next) > Date.now())) {
      lockCopy('副本授权已变化，请重新登录')
      return
    }
    const keepInput = !opening && (submittedBody !== copyBody.value ||
      ((action === 'read' || action === 'verify') && copyDirty.value))
    if (current && action !== 'choose') updateCatalog(current, next)
    if (opening || next.personal_schema !== 1) resetPersonal()
    else if (next.personal_view && !personalDirty.value && next.personal_view.date === personalDate.value &&
             personalView.value?.pending && next.personal_view.op_no === personalView.value.op_no) {
      personalView.value = { ...next.personal_view, ticket: next.ticket, revision: next.revision ?? 0,
        verified_at: next.verified_at ?? 0, verify_due_at: due(next), expires_at: next.expires_at }
      personalText.value = next.personal_view.body
      personalNotice.value = next.personal_view.offline ? '离线，仅显示本机状态' : ''
    }
    copySession.value = next
    if (!keepInput) copyBody.value = next.draft ?? next.body ?? copyLast.value?.body ?? ''
    if (opening && next.mode && (next.mode !== 'unset' || action === 'resume')) restoreChoice(next.mode)
    if (action === 'choose') { restoreChoice(next.mode); materialNotice.value = '' }
    if (action !== 'verify') copyNotice.value = copyDirty.value ? '已核对本机版本，当前输入仍未保存' : ''
    scheduleCopy(next)
  } catch (error) {
    if (epoch !== copyEpoch) return
    if ((action === 'logout' && !(error instanceof ApiError && error.status === 507)) ||
        (error instanceof ApiError && [401, 403].includes(error.status))) {
      const reasons: Record<string, string> = { PERSON_DISABLED: '账号已停用，副本已锁定',
        REVIEW_REQUIRED: '请先核对园方审核状态', CLASS_REQUIRED: '请先本人选班',
        PROFILE_REQUIRED: '无已授权档案，未创建新档案' }
      lockCopy(error instanceof ApiError && reasons[error.code ?? ''] || '副本已锁定，服务器会话状态请重新核验')
    } else {
      copyNotice.value = error instanceof ApiError && error.status === 507
        ? '磁盘写入失败，请检查空间并重试，未保存输入请勿关闭' : opening ? '园所未连接或核验未完成，可重开有效副本或继续纯本机工作' :
        '操作未确认，已保留原输入和版本，请核对本机记录'
    }
  } finally { if (epoch === copyEpoch) copyBusy.value = false }
}
const pageBusy = computed(
  () =>
    copyBusy.value || copyRescue.value ||
    workbenchBusy.value ||
    observationsBusy.value ||
    editorBusy.value ||
    weeklyListBusy.value ||
    weeklyEditorBusy.value ||
    listeningListBusy.value ||
    listeningEditorBusy.value ||
    curriculumEditorBusy.value ||
    exportBusy.value,
)

type ModuleKey =
  | 'workbench'
  | 'todos'
  | 'daily'
  | 'weekly'
  | 'observations'
  | 'listening'
  | 'curriculum'
  | 'collaboration'
  | 'settings'

/** The highlighted module button for the mounted route. */
const activeModule = computed<ModuleKey>(() => {
  switch (view.value.name) {
    case 'workbench':
      if (view.value.panel === 'daily') return 'daily'
      if (view.value.panel === 'todos') return 'todos'
      return 'workbench'
    case 'editor':
      return 'daily'
    case 'weekly-plans':
    case 'weekly-editor':
      return 'weekly'
    case 'observations':
    case 'observation-editor':
      return 'observations'
    case 'listening-records':
    case 'listening-editor':
      return 'listening'
    case 'curriculum-plans':
    case 'curriculum-editor':
      return 'curriculum'
    case 'settings':
      return view.value.section === 'collaboration'
        ? 'collaboration'
        : 'settings'
    default:
      return 'workbench'
  }
})

const MODULE_LABELS: Record<ModuleKey, string> = {
  workbench: '工作台', todos: '个人待办', daily: '日计划', weekly: '周计划',
  observations: '游戏观察', listening: '一对一倾听', curriculum: '课程审议',
  collaboration: '在线协作', settings: '设置',
}
const ALL_MODULE_KEYS: ModuleKey[] = [
  'workbench', 'todos', 'daily', 'weekly', 'observations', 'listening',
  'curriculum', 'collaboration', 'settings',
]
/** Host-declared modules; the stable package omits hidden business modules. */
const allowedModules = ref<Set<string>>(new Set(ALL_MODULE_KEYS))
function moduleEnabled(module: ModuleKey): boolean {
  return allowedModules.value.has(module)
}
function applyAllowedModules(value: unknown): void {
  if (!Array.isArray(value)) {
    allowedModules.value = new Set(ALL_MODULE_KEYS)
    return
  }
  allowedModules.value = new Set(
    value.filter((item): item is string => typeof item === 'string'),
  )
}
const moduleNavExpanded = ref(true)
const activeModuleLabel = computed(() => MODULE_LABELS[activeModule.value])
/**
 * One prominent 返回工作台 entry for every non-home page (2026-11-19 item 3).
 * It reuses goModule('workbench'), so the module-nav blocked state and the
 * unified leave coordinator (save/conflict/draft/close guards) still apply.
 */
const railBackVisible = computed(
  () =>
    !(
      view.value.name === 'workbench' &&
      (view.value.panel ?? 'home') === 'home'
    ),
)
watch(
  () => {
    const current = view.value
    return [current.name, current.name === 'workbench' ? current.panel : undefined] as const
  },
  ([name, panel]) => {
    moduleNavExpanded.value = name === 'workbench' && (panel === undefined || panel === 'home')
  },
  { immediate: true },
)
let pageBusySeq = 0
let pageBusyRetry: ReturnType<typeof setTimeout> | null = null
let pageBusyAlive = true

function schedulePageBusyRetry(seq: number): void {
  if (!pageBusyAlive || seq !== pageBusySeq) return
  // A newer state always takes over the retry responsibility. Keeping the
  // old timer would let it expire for a stale seq and leave the host busy.
  if (pageBusyRetry !== null) clearTimeout(pageBusyRetry)
  pageBusyRetry = setTimeout(() => {
    pageBusyRetry = null
    if (pageBusyAlive && seq === pageBusySeq) void syncPageBusy()
  }, 200)
}

async function syncPageBusy(): Promise<void> {
  const seq = ++pageBusySeq
  const busy = pageBusy.value
  const bridge = runtimeHost()?.api?.set_page_busy
  if (typeof bridge !== 'function' || !pageTicket) return
  try {
    const result = await bridge({ busy, seq, page_ticket: pageTicket })
    if (!pageBusyAlive) return
    if (!result || result.accepted === false) {
      // A pre-ready page or a lost reply must retry the current final state;
      // it must not wait for another editor change to release the host.
      schedulePageBusyRetry(seq)
    }
  } catch {
    // Retry the same current state independently; the close path still
    // re-checks the page-side state before allowing.
    schedulePageBusyRetry(seq)
  }
}

watch(pageBusy, () => {
  void syncPageBusy()
})

/**
 * Make the host's write barrier observe the current idle page before the
 * final allow.  The host refuses complete_close while it still sees a page
 * write; a barrier update that was still in flight would otherwise turn an
 * ordinary close into the misleading 「关闭已取消」 notice.  No allow is sent
 * unless the host accepted the idle state; content stays untouched either
 * way.
 */
async function flushPageBusyForClose(): Promise<boolean> {
  if (pageBusy.value) return false
  const bridge = runtimeHost()?.api?.set_page_busy
  if (typeof bridge !== 'function' || !pageTicket) return true
  const seq = ++pageBusySeq
  try {
    const result = await bridge({ busy: false, seq, page_ticket: pageTicket })
    if (!pageBusyAlive) return false
    if (pageBusy.value) return false
    return !result || result.accepted !== false
  } catch {
    return false
  }
}
/** D3-U U1 update panel; no install action exists in this slice. */
const updateOpen = ref(false)
const updateStatus = ref<UpdateStatus | null>(null)
const updateChecking = ref(false)
const updateSwitching = ref(false)
const updateOperationBusy = computed(
  () => updateChecking.value || updateSwitching.value,
)
/** U2: one install intent; cleared when the close attempt is canceled. */
const installRequested = ref(false)
const installError = ref('')
let updatePollTimer: ReturnType<typeof setTimeout> | null = null
let updateSeq = 0
let updateStartupPending = false
/** One proactive failed-install prompt per plan per window session. */
const promptedInstallFailurePlans = new Set<string>()
const activeCloseId = ref<string | null>(null)
/**
 * Resolution of each close attempt, keyed by request id. A late reply or a
 * late notification can only ever touch its own request: a canceled request
 * is never revived and a newer request is never overwritten.
 */
const closeVerdicts = new Map<string, 'allowed' | 'canceled' | 'unresolved'>()
/** One user-facing cancel notice per close request (reason may arrive late). */
const closeCancelNotified = new Set<string>()
const closeAbortReasons = new Map<string, string>()
const CLOSE_ABORT_NOTICE_WAIT_MS = 300
const CLOSE_ABORT_MESSAGES: Record<string, string> = {
  save_in_flight:
    '原生保存仍在进行，本次关闭未执行；当前内容和编辑已保留，请等待保存完成后再关闭',
  ai_tasks_active:
    '仍有 AI 任务正在进行，本次关闭未执行；当前内容已保留，请稍后重新关闭',
  ai_keep_waiting:
    '已选择继续等待 AI 任务，本次关闭未执行；当前内容已保留',
  ai_drain_failed:
    'AI 任务未能安全停止，本次关闭未执行；当前内容已保留，请稍后重试',
  destroy_failed:
    '窗口未能关闭，本次关闭未执行；当前内容和编辑已保留，请稍后重试',
  timeout:
    '关闭确认超时，本次关闭未执行；当前内容已保留，可以继续编辑或重新关闭',
  superseded:
    '已有新的关闭请求，本次关闭已撤销；当前内容已保留',
  renderer_recovery:
    '窗口恢复期间本次关闭已撤销；当前内容已保留',
  close_denied:
    '关闭未完成，窗口仍打开；当前内容已保留',
}
function closeAbortMessage(reason: string): string {
  return CLOSE_ABORT_MESSAGES[reason]
    ?? '关闭未完成，窗口仍打开；当前内容已保留，请稍后重新关闭'
}
/** Give a host abort notice a short chance to replace the generic notice. */
async function waitForCloseAbortNotice(closeRequestId: string): Promise<void> {
  const deadline = Date.now() + CLOSE_ABORT_NOTICE_WAIT_MS
  while (!closeCancelNotified.has(closeRequestId) && Date.now() < deadline) {
    await new Promise((resolve) => setTimeout(resolve, 20))
  }
}
/**
 * Close requests the page is still handling (from the `onRequestClose` entry
 * until this handler answers or defers them). The host treats the request as
 * in flight from the moment it is announced — including the wait for an
 * in-flight native save, before any coordinator entry exists (R1, §12.3).
 */
const openCloseIds = new Set<string>()
/**
 * Authoritative cancels (`close_aborted`) and host-replaced close requests
 * for ids the page is still handling: recorded by id and re-checked after
 * every relevant await so a retired request never sends allow/deny,
 * re-freezes the page or occupies a newer request.
 */
const abortedCloseIds = new Set<string>()
/**
 * Close requests whose authority is still being confirmed with the host
 * (`get_close_state` must answer ``pending`` twice with the same host
 * generation before a request may act or retire anything, R1 §14.3/§15.3).
 * While this is non-empty an already-open close handler must not take its
 * decisive action: the in-flight save could resolve inside that confirmation
 * window, and a replaced request that slips through here would send an allow
 * the host already invalidated.
 */
const verifyingCloseIds = new Set<string>()
/**
 * The highest host generation already confirmed and acted upon (R1 §15.3).
 * A confirmation or announcement at or below it was produced before a newer
 * request the page already accepted: it may never act or retire anything,
 * regardless of when it is delivered.
 */
const acceptedCloseGeneration = ref(0)
const CLOSE_VERIFICATION_GATE_MS = 10000

/**
 * D2 §4.3 close-time AI task choice: with live tasks the page asks
 * "继续等待 / 停止等待并退出" and passes the explicit ``task_choice`` to the
 * host; the host re-checks and refuses an unconfirmed allow. The pending
 * choice is bound to its exact close request id + generation so an abort or a
 * replacement can retire it without ever answering an old request.
 */
const closeChoice = ref<{
  requestId: string
  generation: number
  resolve: (choice: 'keep_waiting' | 'stop_and_exit') => void
} | null>(null)
const closeChoiceVisible = computed(() => closeChoice.value !== null)

function promptCloseTaskChoice(
  requestId: string,
  generation: number,
): Promise<'keep_waiting' | 'stop_and_exit'> {
  return new Promise((resolve) => {
    closeChoice.value = { requestId, generation, resolve }
  })
}

function resolveCloseTaskChoice(choice: 'keep_waiting' | 'stop_and_exit'): void {
  const pending = closeChoice.value
  if (!pending) return
  closeChoice.value = null
  pending.resolve(choice)
}

/** Retire a pending choice for an aborted / replaced request (R13). */
function cancelCloseChoice(requestId: string): void {
  const pending = closeChoice.value
  if (pending && pending.requestId === requestId) {
    closeChoice.value = null
    pending.resolve('keep_waiting')
  }
}

type LiveProbe = 'live' | 'none' | 'unknown'

/**
 * Whether any live AI task exists in one source. Pages through the complete
 * task list (cursor-ordered ascending) and never treats a truncated/failed
 * read as "no tasks": an unknown result is handled like "may have live tasks".
 */
async function probeLiveSource(source: 'daily_plan' | 'game_observation'): Promise<LiveProbe> {
  const MAX_PAGES = 100
  let cursor: string | null = null
  let pages = 0
  try {
    do {
      let query = 'limit=100'
      if (cursor) query += `&cursor=${encodeURIComponent(cursor)}`
      const path =
        source === 'game_observation'
          ? '/api/local/ai/observation-tasks'
          : '/api/local/ai/tasks'
      const data = await apiGet<AiTaskList>(`${path}?${query}`)
      if (data.items.some((task) => isLiveTask(task))) return 'live'
      cursor = data.next_cursor
      pages += 1
    } while (cursor && pages < MAX_PAGES)
    return cursor ? 'unknown' : 'none'
  } catch (err) {
    // A legitimately uninitialised profile can never have tasks: the host's
    // no_profile snapshot is 0, so the reviewed D1 close proceeds normally.
    if (
      err instanceof ApiError &&
      (err.code === 'LOCAL_PROFILE_REQUIRED' || err.status === 404)
    ) {
      return 'none'
    }
    // Any real read/communication failure is NOT "no tasks".
    return 'unknown'
  }
}

/**
 * Both AI sources participate in the global close/update barrier (Contract
 * §8). A failure in either source is conservative; a live task in either
 * source forces the explicit choice.
 */
async function probeLiveTasks(): Promise<LiveProbe> {
  const daily = await probeLiveSource('daily_plan')
  if (daily === 'live') return 'live'
  if (!moduleEnabled('observations')) return daily === 'unknown' ? 'unknown' : 'none'
  const observation = await probeLiveSource('game_observation')
  if (observation === 'live') return 'live'
  if (daily === 'unknown' || observation === 'unknown') return 'unknown'
  return 'none'
}

let editorBridge: LeaveEditor | null = null

/** The settings / candidate / weekly draft currently blocking every leave. */
/** The exact structured target list for the current settings draft. */
function currentSettingsTargets(): SettingsDraftTarget[] {
  if (!isSettingsDraftBlocking()) return []
  return settingsViewRef.value?.draftTargets?.() ?? []
}

/** Focus one structured target in the same mounted Settings instance. */
function focusSettingsTarget(target: SettingsDraftTarget): void {
  settingsViewRef.value?.focusTarget?.(target)
}

function currentBlockingDraft(): BlockingDraft | null {
  if (copyBusy.value || copyDirty.value || personalDirty.value || copyRescue.value) {
    return { kind: 'material', message: '在线副本尚未安全落盘，请先完成本机保存' }
  }
  const workbenchDraft = workbenchRef.value?.blockingDraft?.()
  if (workbenchDraft) return workbenchDraft
  if (observationsBusy.value) {
    return {
      kind: 'material',
      message: '观察记录正在提交：请等待结果后再离开当前页面',
    }
  }
  if (weeklyListBusy.value) {
    return {
      kind: 'weekly',
      message: '周计划创建仍在进行：请等待结果后再离开当前页面',
    }
  }
  if (weeklyEditorBusy.value) {
    return {
      kind: 'weekly',
      message: '周计划保存、确认或导出仍在进行：请等待结果后再离开当前页面',
    }
  }
  if (listeningListBusy.value) {
    return {
      kind: 'listening',
      message: '倾听记录创建仍在进行：请等待结果后再离开当前页面',
    }
  }
  if (listeningEditorBusy.value) {
    return {
      kind: 'listening',
      message: '倾听记录保存、照片提交或 Word 导出仍在进行：请等待结果后再离开当前页面',
    }
  }
  if (curriculumEditorBusy.value) {
    return {
      kind: 'material',
      message: '课程审议保存或 Word 导出仍在进行：请等待结果后再离开当前页面',
    }
  }
  if (isSettingsDraftBlocking()) {
    const targets =
      settingsDraftTargets.value.length > 0
        ? settingsDraftTargets.value
        : currentSettingsTargets()
    const hasOnline = targets.some(
      (target) => target.kind === 'online-collaboration',
    )
    const hasOther = targets.some(
      (target) => target.kind !== 'online-collaboration',
    )
    return {
      kind: 'settings',
      message: hasOnline
        ? hasOther
          ? '设置或在线协作尚未完成：请先完成设置预览/取消，或处理在线协作预览/回执'
          : '在线协作尚未完成：请先处理预览或待核对写入'
        : '设置修改尚未确认：请先完成预览确认或取消编辑',
      targets,
    }
  }
  return editorBridge?.blockingDraft?.() ?? null
}

const describeSaveFailure = (outcome: SaveOutcome): string => {
  switch (outcome) {
    case 'conflict':
      return '内容版本冲突：请先处理冲突，未离开当前页面'
    case 'indeterminate':
      return '保存结果待核对：未离开当前页面，请先核对服务端内容'
    case 'failed':
      return '保存失败：已保留输入，未离开当前页面'
    default:
      return '保存未完成：已保留输入，未离开当前页面'
  }
}

function isEditableShortcutTarget(target: EventTarget | null): boolean {
  const element = target as HTMLElement | null
  if (!element) return false
  const tag = element.tagName?.toLowerCase()
  return tag === 'input'
    || tag === 'textarea'
    || tag === 'select'
    || element.isContentEditable === true
}

/**
 * One save shortcut for every document editor.  The registered editor bridge
 * owns the real save/conflict/failure path; settings/workbench/todo get a
 * generic browser event so their own components can opt in without a cross-file
 * write.  Ctrl+Z inside a text control is left to the browser's native undo and
 * IME composition; outside a text control it dispatches an optional app undo.
 */
async function saveCurrentDocumentShortcut(): Promise<void> {
  if (closeLocked.value || pageBusy.value || maintenanceLocked.value) return
  if (editorBridge) {
    const outcome = await editorBridge.saveCurrent()
    if (outcome === 'saved' || outcome === 'unchanged') {
      ElMessage.success(outcome === 'saved' ? '已保存当前文稿' : '当前文稿没有待保存修改')
    } else if (outcome === 'indeterminate') {
      ElMessage.warning('保存结果待核对：请先核对原请求，未自动重发')
    } else if (outcome === 'conflict') {
      ElMessage.warning('保存遇到版本冲突：当前输入已保留，请按页面提示处理')
    } else {
      ElMessage.warning('保存未完成：当前输入已保留，请按页面提示处理后重试')
    }
    return
  }
  if (view.value.name === 'settings') {
    const editor = settingsViewRef.value?.editorState?.()
    if (editor?.open && settingsViewRef.value?.confirmEditor) {
      settingsViewRef.value.confirmEditor()
      return
    }
  }
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent('kgm-request-save'))
  }
}

function onShortcutKeydown(event: KeyboardEvent): void {
  if (event.defaultPrevented || event.altKey || event.shiftKey) return
  if (!(event.ctrlKey || event.metaKey)) return
  const key = event.key.toLowerCase()
  if (key === 's') {
    // Never let the embedded browser open its own Save Page dialog.
    event.preventDefault()
    event.stopPropagation()
    void saveCurrentDocumentShortcut()
    return
  }
  if (key === 'z') {
    if (isEditableShortcutTarget(event.target)) return
    event.preventDefault()
    if (typeof window !== 'undefined') {
      window.dispatchEvent(new CustomEvent('kgm-request-undo'))
    }
  }
}

/**
 * Make a blocked settings action visibly fail at the top of the page. This is/**
 * Make a blocked settings action visibly fail at the top of the page. This is
 * called only when an action is refused, never for ordinary field edits or
 * draft-target refreshes, so it does not fight scrolling or focus.
 */
function scrollBlockedDraftNoticeIntoView(): void {
  void nextTick().then(() => {
    if (typeof document === 'undefined') return
    const element = document.querySelector(
      '[data-d1="blocked-draft-notice"]',
    ) as HTMLElement | null
    element?.scrollIntoView?.({ block: 'center' })
  })
}

/** Keep one shell-mounted notice for the exact structured draft. */
function notifyBlockedDraft(draft: BlockingDraft): void {
  const targets = draft.targets ?? []
  blockedDraftNotice.value = targets.length > 0 ? { ...draft, targets } : null
  if (blockedDraftNotice.value?.kind === 'settings') {
    scrollBlockedDraftNoticeIntoView()
  }
}

function blockedTargetKey(target: SettingsDraftTarget): string {
  return `${target.kind}:${target.id ?? ''}`
}

const BLOCKED_TARGET_LABELS: Record<SettingsDraftTargetKind, string> = {
  profile: '姓名与园所',
  class: '当前班级',
  term: '学期',
  'new-term': '新增学期',
  override: '日历例外',
  preview: '影响预览',
  'pending-confirm': '未确认提交回执',
  'context-read': '最新配置读取',
  'ai-config': 'AI 配置',
  'ai-prompts': 'AI 指导',
  'game-config': '班级游戏配置',
  'online-collaboration': '在线协作（待核对或预览）',
  feedback: '问题反馈草稿',
}

function blockedTargetLabel(target: SettingsDraftTarget): string {
  const base = BLOCKED_TARGET_LABELS[target.kind]
  if (target.kind !== 'term') return base
  const term = context.value?.terms.find((item) => item.id === target.id)
  return term ? `${base}：${term.name}` : base
}

function dismissBlockedDraft(): void {
  blockedDraftNotice.value = null
}

/** Focus one blocked target in place; this never confirms or cancels. */
function goToBlockedTarget(target: SettingsDraftTarget): void {
  if (view.value.name === 'settings') {
    focusSettingsTarget(target)
    return
  }
  if (blockedDraftNotice.value?.kind !== 'settings') return
  void leaveForAction('settings', () =>
    goSettings(target.kind === 'online-collaboration' ? 'collaboration' : undefined),
  ).then((outcome) => {
    if (outcome !== 'left') return
    setTimeout(() => focusSettingsTarget(target), 0)
  })
}

const coordinator = new LeaveCoordinator(
  {
    isDirty: () => editorBridge?.isDirty() ?? false,
    identity: () => editorBridge?.identity() ?? 'no-editor',
    settle: async () => {
      await editorBridge?.settle?.()
    },
    saveCurrent: async () =>
      (await editorBridge?.saveCurrent()) ?? 'unchanged',
    blockingDraft: () => currentBlockingDraft(),
  },
  {
    describeFailure: describeSaveFailure,
    onFailure: (message) => ElMessage.warning(message),
    onBlocked: (draft) => notifyBlockedDraft(draft),
  },
)

let editorBridgeOwner: string | null = null

function registerEditorFor(owner: string | null, bridge: LeaveEditor | null): void {
  if (bridge) {
    editorBridge = bridge
    editorBridgeOwner = owner
    return
  }
  // A late null from an unmounted page may only clear the bridge it still
  // owns. A newer page's bridge is never removed by an old unmount.
  if (owner !== null && editorBridgeOwner === owner) {
    editorBridge = null
    editorBridgeOwner = null
  }
}

function registerEditor(bridge: LeaveEditor | null): void {
  // Existing daily/observation pages and the Node harnesses call this one
  // entry. The current view supplies the instance identity so a late null
  // cannot clear another page's bridge.
  if (view.value.name === 'observation-editor') {
    registerEditorFor(`observation:${view.value.observationId}`, bridge)
    return
  }
  if (view.value.name === 'editor') {
    registerEditorFor(
      `daily:${view.value.planDate}:${view.value.planId ?? ''}`,
      bridge,
    )
    return
  }
  if (view.value.name === 'weekly-editor') {
    registerWeeklyEditor(bridge)
    return
  }
  if (bridge) {
    editorBridge = bridge
    editorBridgeOwner = null
  }
}

function registerWeeklyEditor(bridge: LeaveEditor | null): void {
  if (bridge) {
    weeklyBridge = bridge
    weeklyBridgePlanId =
      view.value.name === 'weekly-editor' ? view.value.planId : null
    editorBridge = bridge
    editorBridgeOwner = weeklyBridgePlanId
      ? `weekly:${weeklyBridgePlanId}`
      : null
    return
  }
  // The weekly editor emits null on reset/unmount. Only the same plan may
  // clear the currently registered bridge; an old plan's late null is inert.
  if (
    view.value.name !== 'weekly-editor' ||
    view.value.planId !== weeklyBridgePlanId
  ) {
    return
  }
  if (editorBridge === weeklyBridge) {
    editorBridge = null
    editorBridgeOwner = null
  }
  weeklyBridge = null
  weeklyBridgePlanId = null
  weeklyEditorBusy.value = false
}

function onWeeklyEditorBusy(payload: {
  identity: string
  busy: boolean
}): void {
  if (view.value.name !== 'weekly-editor') return
  const current = weeklyBridge?.identity()
  // Only the currently registered editor may change the weekly barrier.
  // A message with no current bridge has no owner (for example after reset
  // or a failed reload); accepting it would let an old identity block
  // navigation/close forever. Real unknown state stays busy through the
  // registered controller's own blockingDraft.
  if (current === undefined || payload.identity !== current) return
  weeklyEditorBusy.value = payload.busy
}

function onWeeklyListBusy(value: boolean): void {
  if (view.value.name !== 'weekly-plans') return
  weeklyListBusy.value = value
}

function clearWeeklyState(): void {
  if (editorBridge === weeklyBridge) {
    editorBridge = null
    editorBridgeOwner = null
  }
  weeklyBridge = null
  weeklyBridgePlanId = null
  weeklyEditorBusy.value = false
}

function registerListeningList(owner: string | null, bridge: LeaveEditor | null): void {
  if (bridge) {
    listeningListBridge = bridge
    listeningListOwner = owner
    registerEditorFor(owner, bridge)
    return
  }
  if (listeningListOwner === owner) {
    if (editorBridge === listeningListBridge) {
      editorBridge = null
      editorBridgeOwner = null
    }
    listeningListBridge = null
    listeningListOwner = null
    listeningListBusy.value = false
    registerEditorFor(owner, null)
  }
}

function onListeningListBusy(payload: { owner: string; busy: boolean }): void {
  if (view.value.name !== 'listening-records') return
  if (payload.owner !== listeningListOwner) return
  listeningListBusy.value = payload.busy
}

function registerListeningEditor(
  owner: string | null,
  bridge: LeaveEditor | null,
): void {
  if (bridge) {
    listeningEditorBridge = bridge
    listeningEditorOwner = owner
    registerEditorFor(owner, bridge)
    return
  }
  if (listeningEditorOwner === owner) {
    if (editorBridge === listeningEditorBridge) {
      editorBridge = null
      editorBridgeOwner = null
    }
    listeningEditorBridge = null
    listeningEditorOwner = null
    listeningEditorBusy.value = false
    registerEditorFor(owner, null)
  }
}

function onListeningEditorBusy(payload: {
  owner: string
  busy: boolean
}): void {
  if (view.value.name !== 'listening-editor') return
  if (payload.owner !== listeningEditorOwner) return
  listeningEditorBusy.value = payload.busy
}

function clearListeningState(): void {
  listeningListBusy.value = false
  listeningEditorBusy.value = false
  if (editorBridge === listeningListBridge || editorBridge === listeningEditorBridge) {
    editorBridge = null
    editorBridgeOwner = null
  }
  listeningListBridge = null
  listeningListOwner = null
  listeningEditorBridge = null
  listeningEditorOwner = null
}

function registerCurriculumEditor(
  owner: string | null,
  bridge: LeaveEditor | null,
): void {
  if (bridge) {
    curriculumEditorBridge = bridge
    curriculumEditorOwner = owner
    registerEditorFor(owner, bridge)
    return
  }
  if (curriculumEditorOwner === owner) {
    if (editorBridge === curriculumEditorBridge) {
      editorBridge = null
      editorBridgeOwner = null
    }
    curriculumEditorBridge = null
    curriculumEditorOwner = null
    curriculumEditorBusy.value = false
    registerEditorFor(owner, null)
  }
}

function onCurriculumEditorBusy(payload: {
  owner: string
  busy: boolean
}): void {
  if (view.value.name !== 'curriculum-editor') return
  if (payload.owner !== curriculumEditorOwner) return
  curriculumEditorBusy.value = payload.busy
}

function clearCurriculumState(): void {
  curriculumEditorBusy.value = false
  if (editorBridge === curriculumEditorBridge) {
    editorBridge = null
    editorBridgeOwner = null
  }
  curriculumEditorBridge = null
  curriculumEditorOwner = null
}

function updateContext(next: LocalContext): void {
  context.value = next
  bootState.value = next.status === 'ready' ? 'ready' : 'uninitialized'
  if (next.status === 'uninitialized') view.value = { name: 'setup' }
  else if (view.value.name === 'setup') {
    view.value = { name: 'workbench', panel: 'home' }
  }
  initializeTheme(next)
  if (next.status === 'ready' && next.profile?.id) {
    void desktopPreferences.setProfile(next.profile.id).then(() => {
      if (
        setupGuideSeen.value
        && !desktopPreferences.state.firstRunGuideSeen
      ) {
        void desktopPreferences.update({ firstRunGuideSeen: true })
      }
    })
  } else {
    desktopPreferences.clear()
  }
}

/**
 * Start the optional Nextcloud background todo sync exactly once, and only when
 * the component is installed.  A deselected component leaves no timer and no
 * status probe running; local todos work normally without it.
 */
function startNextcloudRunnerIfInstalled(): void {
  if (!nextcloudInstalled.value || todoSyncRunner !== null) return
  todoSyncRunner = createTodoSyncRunner({
    store: todoSyncRunnerStore,
    intervalMinutes: () => desktopPreferences.state.todoSyncMinutes,
    onSynced: async () => {
      if (todoSyncRunnerStore.state.status) {
        rememberWorkbenchSyncStatus(todoSyncRunnerStore.state.status)
      }
      if (context.value?.profile?.id) await todoStore.load(context.value.profile.id)
    },
  })
  todoSyncRunner.start()
}

async function reloadContext(): Promise<LocalContext> {
  const next = await apiGet<LocalContext>('/api/local/context')
  await loadOptionalComponents()
  updateContext(next)
  return next
}

interface OptionalComponentsPayload {
  components?: Array<{ component?: string; installed?: boolean }>
  nextcloud_installed?: boolean
}

/** Read the install-time optional-component registration (display-safe). */
async function loadOptionalComponents(): Promise<void> {
  try {
    const payload = await apiGet<OptionalComponentsPayload>('/api/local/components')
    nextcloudInstalled.value = payload.nextcloud_installed === true
    startNextcloudRunnerIfInstalled()
  } catch {
    // A missing/failed probe keeps the component hidden; it never invents use.
    nextcloudInstalled.value = false
  }
}

async function onMaintenanceRecovered(): Promise<void> {
  try {
    // A restore discards the old profile's theme intent/queue and weekly
    // editor requests; the reload below reads the restored profile in a new
    // epoch. resetForContext itself never reads the retired runtime.
    weeklyEditorRef.value?.resetForContext()
    listeningEditorRef.value?.resetForContext()
    listeningListRef.value?.resetForContext()
    curriculumEditorRef.value?.resetForContext()
    resetTheme('restore')
    setupReplayOpen.value = false
    await reloadContext()
    if (context.value?.profile?.id) {
      await desktopPreferences.load(context.value.profile.id, true)
    }
    maintenanceOpen.value = false
    ElMessage.success('恢复完成，已重新读取本地资料')
  } catch (err) {
    ElMessage.error(`恢复后读取资料失败：${String(err)}`)
  }
}

function onMaintenanceCompleted(completion: {
  kind: string
  target?: 'local' | 'webdav' | 'nextcloud'
}): void {
  if (completion.kind === 'backup') {
    ElMessage.success(
      completion.target === 'webdav'
        ? 'WebDAV 备份已创建'
        : completion.target === 'nextcloud'
          ? 'Nextcloud 备份已创建'
          : '完整本地备份已创建',
    )
  }
}

/** Open the panel only from a stable page: an unconfirmed draft blocks it. */
function openMaintenance(): void {
  if (maintenanceLocked.value) return
  const draft = currentBlockingDraft()
  if (draft) {
    notifyBlockedDraft(draft)
    ElMessage.warning(draft.message)
    return
  }
  maintenanceOpen.value = true
}

/** Recompute the notice from the live structured targets. */
function refreshBlockedNotice(): void {
  if (!settingsDraftActive.value) {
    blockedDraftNotice.value = null
    return
  }
  if (blockedDraftNotice.value?.kind !== 'settings') return
  const targets =
    settingsDraftTargets.value.length > 0
      ? settingsDraftTargets.value
      : currentSettingsTargets()
  blockedDraftNotice.value =
    targets.length > 0
      ? { ...blockedDraftNotice.value, targets }
      : null
}

watch(
  () => [settingsDraftActive.value, settingsDraftTargets.value] as const,
  () => refreshBlockedNotice(),
  { deep: true },
)

function isSettingsDraftBlocking(): boolean {
  return view.value.name === 'settings' && settingsDraftActive.value
}

async function requestLeave(
  action:
    | {
        kind: 'calendar' | 'date' | 'term' | 'observations' | 'settings'
        target_key?: string
      }
    | { kind: 'close'; closeRequestId: string }
    | { kind: 'weekly'; target_key: string }
    | { kind: 'listening'; target_key: string },
  run: () => Promise<'left' | 'stayed'> | 'left' | 'stayed',
): Promise<'left' | 'stayed' | 'busy'> {
  if (
    action.kind !== 'close' &&
    (closeLocked.value || closeFinalAllowed.value)
  ) {
    // The close-specific freeze covers every page's navigation: the window
    // may be destroyed as soon as the host honors the allow (R1).
    ElMessage.warning('关闭请求处理中：窗口可能即将关闭，暂不可离开当前页面')
    return 'stayed'
  }
  if (maintenanceLocked.value) {
    ElMessage.warning('备份/恢复操作进行中：请先完成或取消当前维护面板')
    return 'stayed'
  }
  if (
    workbenchBusy.value
    && (action.kind === 'close' || action.kind === 'settings')
  ) {
    ElMessage.warning(
      '个人待办写入或未决结果尚未核对：请先回到工作台个人待办查询或重试',
    )
    return 'stayed'
  }
  // Candidate / settings drafts are checked inside the single leave
  // coordinator, *after* the body save (spec §5.4 ordering): settle → body
  // save → draft check → close handshake. No early short-circuit here.
  const leaveAction = { ...action, run }
  return coordinator.requestLeave(leaveAction)
}

// --- navigation actions -----------------------------------------------------

async function goWorkbench(
  panel: 'home' | 'todos' | 'daily' = 'home',
): Promise<'left' | 'stayed'> {
  editorBridge = null
  editorBridgeOwner = null
  weeklyListBusy.value = false
  clearWeeklyState()
  clearListeningState()
  clearCurriculumState()
  view.value = { name: 'workbench', panel }
  return 'left'
}

/** The settings page "back to workbench" navigation (R5). */
function onSettingsLeave(
  run: () => Promise<'left' | 'stayed'> | 'left' | 'stayed',
): void {
  void leaveForAction('calendar', run)
}

async function goSettings(
  section?: 'collaboration' | 'feedback',
): Promise<'left' | 'stayed'> {
  clearListeningState()
  view.value = section
    ? { name: 'settings', section }
    : { name: 'settings' }
  return 'left'
}

function openSettingsView(section?: 'collaboration' | 'feedback'): void {
  void leaveForAction('settings', () => goSettings(section))
}

async function openSettingsForPrompt(focusPrompt?: string): Promise<void> {
  await leaveForAction('settings', () => {
    view.value = { name: 'settings', focusPrompt }
    return 'left'
  })
}

function onEditorOpenSettings(focus?: string): void {
  void openSettingsForPrompt(focus)
}

function onSettingsSection(section: 'collaboration' | 'feedback' | null): void {
  view.value = section
    ? { name: 'settings', section }
    : { name: 'settings' }
}

function moduleNavBlocked(): boolean {
  if (closeLocked.value || closeFinalAllowed.value) {
    ElMessage.warning('关闭请求处理中：窗口可能即将关闭，暂不可切换页面')
    return true
  }
  return false
}

function moduleUnavailable(module: ModuleKey): boolean {
  if (moduleEnabled(module)) return false
  ElMessage.warning('该模块未在当前版本开放')
  return true
}

/** Top-level module buttons reuse the existing route/leave guards. */
async function goModule(module: ModuleKey): Promise<void> {
  if (moduleNavBlocked() || moduleUnavailable(module)) return
  if (module === 'workbench' || module === 'todos' || module === 'daily') {
    const panel = module === 'workbench' ? 'home' : module
    if (
      view.value.name === 'workbench'
      && (view.value.panel ?? 'home') === panel
    ) {
      return
    }
    // Workbench home/todos and the daily calendar are distinct pages; every
    // switch goes through the existing leave coordinator. From the daily
    // editor the 日计划 module returns to the calendar with the original
    // calendar/saved tab, month and term filter restored.
    await leaveForAction('calendar', () => goWorkbench(panel))
    return
  }
  if (module === activeModule.value) return
  if (module === 'weekly') {
    await openWeeklyPlansFromWorkbench()
    return
  }
  if (module === 'observations') {
    await leaveForAction('observations', () => {
      observationsBusy.value = false
      weeklyListBusy.value = false
      clearWeeklyState()
      clearListeningState()
      clearCurriculumState()
      return 'left'
    })
    return
  }
  if (module === 'listening') {
    await requestLeave(
      { kind: 'listening', target_key: 'listening-list' },
      async (): Promise<'left'> => {
        listeningTermId.value = undefined
        listeningListBusy.value = false
        clearListeningState()
        clearWeeklyState()
        clearCurriculumState()
        view.value = { name: 'listening-records' }
        return 'left'
      },
    )
    return
  }
  if (module === 'curriculum') {
    await requestLeave(
      { kind: 'calendar', target_key: 'curriculum-list' },
      async (): Promise<'left'> => {
        clearCurriculumState()
        clearWeeklyState()
        clearListeningState()
        view.value = { name: 'curriculum-plans' }
        return 'left'
      },
    )
    return
  }
  if (view.value.name === 'settings') {
    onSettingsSection(module === 'collaboration' ? 'collaboration' : null)
    return
  }
  await openSettingsView(module === 'collaboration' ? 'collaboration' : undefined)
}

async function openEditor(
  planDate: string,
  mode: 'open' | 'create',
  planId?: string,
  fromTermId?: string,
): Promise<'left' | 'stayed'> {
  view.value = { name: 'editor', planDate, mode, planId, fromTermId }
  return 'left'
}

/** Workbench home → full personal-todo management, through the leave guard. */
async function openTodosFromWorkbench(): Promise<void> {
  if (closeLocked.value || closeFinalAllowed.value) {
    ElMessage.warning('关闭请求处理中：窗口可能即将关闭，暂不可切换页面')
    return
  }
  await leaveForAction('calendar', () => goWorkbench('todos'))
}

/** Workbench day/list navigation under the close-specific freeze (R1). */
function openEditorFromWorkbench(
  date: string,
  mode: 'open' | 'create',
  planId?: string,
  termId?: string,
): void {
  if (closeLocked.value || closeFinalAllowed.value) {
    ElMessage.warning('关闭请求处理中：窗口可能即将关闭，暂不可切换页面')
    return
  }
  dailyCalendarReturn = workbenchRef.value?.captureDailyCalendarState?.() ?? null
  view.value = { name: 'editor', planDate: date, mode, planId, fromTermId: termId }
}

async function leaveForWeekly(
  targetKey: string,
  run: () => Promise<'left' | 'stayed'> | 'left' | 'stayed',
): Promise<'left' | 'stayed' | 'busy'> {
  if (exportBusy.value) {
    ElMessage.warning('原生保存进行中：请等待保存结果后再离开当前页面')
    return 'stayed'
  }
  return requestLeave(
    { kind: 'weekly', target_key: targetKey },
    async () => {
      const result = await run()
      return result ?? 'left'
    },
  )
}

/** Workbench → weekly list through the unified leave coordinator. */
async function openWeeklyPlansFromWorkbench(): Promise<void> {
  if (closeLocked.value || closeFinalAllowed.value) {
    ElMessage.warning('关闭请求处理中：窗口可能即将关闭，暂不可切换页面')
    return
  }
  await leaveForWeekly('weekly-list', async (): Promise<'left'> => {
    weeklyListBusy.value = false
    weeklyCreatePreset.value = null
    clearWeeklyState()
    view.value = { name: 'weekly-plans' }
    return 'left'
  })
}

/** Weekly list → editor. The target key includes the concrete plan id. */
async function openWeeklyEditorFromList(planId: string): Promise<void> {
  if (closeLocked.value || closeFinalAllowed.value) {
    ElMessage.warning('关闭请求处理中：窗口可能即将关闭，暂不可切换页面')
    return
  }
  // The list emits open only after a real create/existing-plan resolution;
  // its busy watcher may not have delivered false yet. Do not let the list's
  // own completed operation block the transition it just requested.
  weeklyListBusy.value = false
  await leaveForWeekly(`weekly-editor:${planId}`, async (): Promise<'left'> => {
    clearWeeklyState()
    view.value = { name: 'weekly-editor', planId }
    return 'left'
  })
}

/**
 * Weekly editor previous/next week.  The leave coordinator saves and checks
 * the current draft first; an existing week opens its saved draft, while a
 * missing week goes back through the list's normal preview/confirm create
 * flow with this week preset.  The editor never creates a hidden draft.
 */
async function openAdjacentWeeklyWeek(
  payload: { anchor: string; termId: string },
): Promise<void> {
  if (closeLocked.value || closeFinalAllowed.value) {
    ElMessage.warning('关闭请求处理中：窗口可能即将关闭，暂不可切换页面')
    return
  }
  await leaveForWeekly(`weekly-editor-week:${payload.anchor}`, async (): Promise<'left' | 'stayed'> => {
    try {
      const preview = await createWeeklyApi().createPreview(payload.termId, payload.anchor)
      clearWeeklyState()
      if (preview.status === 'existing') {
        weeklyCreatePreset.value = null
        view.value = { name: 'weekly-editor', planId: preview.plan.id }
        return 'left'
      }
      weeklyListBusy.value = false
      weeklyCreatePreset.value = { ...payload, nonce: Date.now() }
      view.value = { name: 'weekly-plans' }
      return 'left'
    } catch (error) {
      ElMessage.error(projectWeeklyError(error).message)
      return 'stayed'
    }
  })
}

/** Weekly editor → list; a failed save/conflict/unknown keeps the editor. */
async function backFromWeeklyEditor(): Promise<void> {
  await leaveForWeekly('weekly-list', async (): Promise<'left'> => {
    clearWeeklyState()
    weeklyListBusy.value = false
    weeklyCreatePreset.value = null
    view.value = { name: 'weekly-plans' }
    return 'left'
  })
}

async function openListeningFromWorkbench(termId?: string): Promise<void> {
  if (moduleUnavailable('listening')) return
  if (closeLocked.value || closeFinalAllowed.value) {
    ElMessage.warning('关闭请求处理中：窗口可能即将关闭，暂不可切换页面')
    return
  }
  await requestLeave(
    { kind: 'listening', target_key: 'listening-list' },
    async (): Promise<'left'> => {
      listeningTermId.value = termId
      listeningListBusy.value = false
      clearListeningState()
      view.value = { name: 'listening-records', termId }
      return 'left'
    },
  )
}

async function openListeningRecordFromList(recordId: string): Promise<void> {
  if (moduleUnavailable('listening')) return
  if (closeLocked.value || closeFinalAllowed.value) {
    ElMessage.warning('关闭请求处理中：窗口可能即将关闭，暂不可切换页面')
    return
  }
  await requestLeave(
    { kind: 'listening', target_key: `listening-editor:${recordId}` },
    async (): Promise<'left'> => {
      listeningListBusy.value = false
      view.value = { name: 'listening-editor', recordId }
      return 'left'
    },
  )
}

async function backFromListeningList(): Promise<void> {
  await requestLeave(
    { kind: 'listening', target_key: 'listening-workbench' },
    async (): Promise<'left'> => {
      clearListeningState()
      view.value = { name: 'workbench', panel: 'home' }
      return 'left'
    },
  )
}

async function backFromListeningEditor(): Promise<void> {
  await requestLeave(
    { kind: 'listening', target_key: 'listening-list' },
    async (): Promise<'left'> => {
      clearListeningState()
      listeningListBusy.value = false
      view.value = { name: 'listening-records', termId: listeningTermId.value }
      return 'left'
    },
  )
}

function openCurriculumFromWorkbench(): void {
  if (moduleUnavailable('curriculum')) return
  if (closeLocked.value || closeFinalAllowed.value) {
    ElMessage.warning('关闭请求处理中：窗口可能即将关闭，暂不可切换页面')
    return
  }
  clearCurriculumState()
  view.value = { name: 'curriculum-plans' }
}

async function openCurriculumFromList(
  recordId: string,
  isNew: boolean,
  defaults: CurriculumContent | null,
): Promise<void> {
  if (moduleUnavailable('curriculum')) return
  if (closeLocked.value || closeFinalAllowed.value) {
    ElMessage.warning('关闭请求处理中：窗口可能即将关闭，暂不可切换页面')
    return
  }
  await requestLeave(
    {
      kind: 'calendar',
      target_key: `curriculum-editor:${recordId}`,
    },
    async (): Promise<'left'> => {
      clearCurriculumState()
      view.value = {
        name: 'curriculum-editor',
        recordId,
        isNew,
        defaults: defaults ?? undefined,
      }
      return 'left'
    },
  )
}

function openCurriculumRecord(
  recordId: string,
  isNew: boolean,
  defaults: CurriculumContent | null,
): void {
  void openCurriculumFromList(recordId, isNew, defaults)
}

async function backFromCurriculumList(): Promise<void> {
  await requestLeave(
    { kind: 'calendar', target_key: 'curriculum-workbench' },
    async (): Promise<'left'> => {
      clearCurriculumState()
      view.value = { name: 'workbench', panel: 'home' }
      return 'left'
    },
  )
}

async function backFromCurriculumEditor(): Promise<void> {
  await requestLeave(
    { kind: 'calendar', target_key: 'curriculum-list' },
    async (): Promise<'left'> => {
      clearCurriculumState()
      view.value = { name: 'curriculum-plans' }
      return 'left'
    },
  )
}

async function openSettingsFromListening(): Promise<void> {
  await leaveForAction('settings', goSettings)
}

function openObservationsFromWorkbench(): void {
  if (moduleUnavailable('observations')) return
  if (closeLocked.value || closeFinalAllowed.value) {
    ElMessage.warning('关闭请求处理中：窗口可能即将关闭，暂不可切换页面')
    return
  }
  observationsBusy.value = false
  weeklyListBusy.value = false
  clearWeeklyState()
  view.value = { name: 'observations' }
}

function requestObservationExport(item: ObservationListItem): void {
  if (moduleUnavailable('observations')) return
  if (closeLocked.value || closeFinalAllowed.value) {
    ElMessage.warning('关闭请求处理中：窗口可能即将关闭，暂不可导出')
    return
  }
  observationsBusy.value = false
  // The editor unmounts immediately after this request; clear its busy flag
  // here so the host write barrier is released before the list export starts.
  editorBusy.value = false
  observationsPreselect.value = item
  view.value = { name: 'observations' }
}

function openObservationFromList(observationId: string): void {
  if (moduleUnavailable('observations')) return
  if (closeLocked.value || closeFinalAllowed.value) {
    ElMessage.warning('关闭请求处理中：窗口可能即将关闭，暂不可切换页面')
    return
  }
  // The list page's create barrier is local to that page; entering the
  // editor must not inherit a stale busy flag from an unmount race.
  observationsBusy.value = false
  view.value = { name: 'observation-editor', observationId }
}

async function leaveForAction(
  kind: 'calendar' | 'date' | 'term' | 'observations' | 'settings',
  run: () => Promise<'left' | 'stayed'> | 'left' | 'stayed',
): Promise<'left' | 'stayed' | 'busy'> {
  if (exportBusy.value) {
    // The native save dialog owns the foreground; the leave waits for its
    // result instead of acting underneath it (spec §12.3).
    ElMessage.warning('原生保存进行中：请等待保存结果后再离开当前页面')
    return 'stayed'
  }
  // The navigation itself only runs after the leave coordinator confirms the
  // save. ``date`` navigation is emitted by the editor's own run callback.
  // The daily editor's 返回月历 shares the calendar kind with ordinary
  // 返回工作台 actions; only the editor path restores the daily calendar.
  const returnsToDailyCalendar = view.value.name === 'editor'
  const execute = async (): Promise<'left' | 'stayed'> => {
    if (kind === 'calendar') {
      editorBridge = null
      editorBridgeOwner = null
      weeklyListBusy.value = false
      clearWeeklyState()
      clearListeningState()
      const restoreCalendar = returnsToDailyCalendar ? dailyCalendarReturn : null
      dailyCalendarReturn = null
      view.value = {
        name: 'workbench',
        panel: returnsToDailyCalendar ? 'daily' : 'home',
      }
      if (restoreCalendar) {
        void nextTick(() => workbenchRef.value?.restoreDailyCalendarState?.(restoreCalendar))
      }
    } else if (kind === 'observations') {
      editorBridge = null
      editorBridgeOwner = null
      weeklyListBusy.value = false
      clearWeeklyState()
      clearListeningState()
      view.value = { name: 'observations' }
    } else if (kind === 'settings') {
      weeklyListBusy.value = false
      clearWeeklyState()
      clearListeningState()
      view.value = { name: 'settings' }
    }
    const result = await run()
    return result ?? 'left'
  }
  const result = await requestLeave({ kind }, execute)
  if (result === 'left') {
    blockedDraftNotice.value = null
    settingsDraftTargets.value = []
  }
  return result
}

async function waitForExportIdle(timeoutMs = 120000): Promise<boolean> {
  const deadline = Date.now() + timeoutMs
  while (exportBusy.value && Date.now() < deadline) {
    await new Promise((resolve) => setTimeout(resolve, 300))
  }
  return !exportBusy.value
}

/**
 * Hold a close handler's decisive action (the allow/deny it is about to
 * send) while a newer close request's authority is still being confirmed
 * with the host (R1 §14.3). The stale request is only retired after the new
 * id was confirmed, so waiting here lets that retirement land first; a
 * bounded deadline keeps a lost confirmation from blocking the page.
 */
async function waitForCloseVerifications(): Promise<void> {
  const deadline = Date.now() + CLOSE_VERIFICATION_GATE_MS
  while (verifyingCloseIds.size > 0 && Date.now() < deadline) {
    await new Promise((resolve) => setTimeout(resolve, 20))
  }
}

// --- close protocol ---------------------------------------------------------

function freezeForClose(closeRequestId: string): void {
  // Freeze *before* the allow leaves the page (spec §11.3/R1): the host may
  // destroy the window as soon as it processes the allow, so no further
  // input, IME or navigation may still be in flight.
  closeFinalAllowed.value = false
  activeCloseId.value = closeRequestId
  closeLocked.value = true
}

function releaseCloseFreeze(): void {
  closeFinalAllowed.value = false
  closeLocked.value = false
  activeCloseId.value = null
}

async function finishClose(closeRequestId: string): Promise<'left' | 'stayed'> {
  // The editor identity the coordinator's clean check validated. Every wait
  // below (and the coordinator's own save before this call) leaves the page
  // editable, so the final decision must be re-checked against this exact
  // identity and the current dirty state just before the freeze (R17).
  const identityAtEntry = editorBridge?.identity() ?? 'no-editor'
  // A newer close request may still be confirming its authority with the
  // host: hold the decisive allow until that is settled. If this request was
  // retired in the meantime (the host confirmed the newer id and the page
  // replaced this one), it must send nothing (R1 §14.3).
  await waitForCloseVerifications()
  if (
    abortedCloseIds.has(closeRequestId) ||
    closeVerdicts.get(closeRequestId) === 'canceled'
  ) {
    closeVerdicts.set(closeRequestId, 'canceled')
    return 'stayed'
  }
  // R17: the wait above (and any save before it) allowed real input. Settle
  // a possibly new IME composition, then re-verify synchronously — between
  // the check and the freeze no await runs, so no input can slip in unseen.
  // New input during the wait keeps the page (spec §11.3: new input cancels
  // the action) instead of being lost to an allow.
  try {
    await editorBridge?.settle?.()
  } catch {
    return 'stayed'
  }
  if (
    abortedCloseIds.has(closeRequestId) ||
    closeVerdicts.get(closeRequestId) === 'canceled'
  ) {
    closeVerdicts.set(closeRequestId, 'canceled')
    return 'stayed'
  }
  // R17 §16.3: re-check every draft (settings page has no editor bridge, a
  // candidate preview edit lives on the editor bridge): a new unconfirmed
  // draft (or an open preview) created during the wait keeps the page — the
  // close never applies, posts or discards it (spec §11.3 / D2 §5.4).
  if (
    workbenchBusy.value ||
    observationsBusy.value ||
    editorBusy.value ||
    weeklyListBusy.value ||
    weeklyEditorBusy.value ||
    curriculumEditorBusy.value
  ) {
    ElMessage.warning(
      workbenchBusy.value
        ? '个人待办写入或未决结果尚未核对：已取消本次关闭，请回到工作台个人待办查询或重试'
        : '页面写操作仍在提交：已取消本次关闭并保留现场，请等待结果后重试',
    )
    return 'stayed'
  }
  const draft = currentBlockingDraft()
  if (draft) {
    notifyBlockedDraft(draft)
    ElMessage.warning(
      draft.kind === 'settings'
        ? '设置修改尚未确认：已取消本次关闭并保留设置输入，请先完成预览确认或取消编辑'
        : draft.message,
    )
    return 'stayed'
  }
  if (
    editorBridge?.isDirty() ||
    (editorBridge?.identity() ?? 'no-editor') !== identityAtEntry
  ) {
    ElMessage.warning(
      '关闭确认期间出现新的未保存输入：已取消本次关闭并保留内容，请先保存或重新关闭窗口',
    )
    return 'stayed'
  }
  freezeForClose(closeRequestId)
  // D2 §4.3: with live AI tasks the page must ask 继续等待 / 停止等待并退出 and
  // pass the explicit task_choice; the host barrier re-checks and refuses an
  // unconfirmed allow. An unknown probe is handled like "may have live tasks".
  let allow = true
  let taskChoice: 'keep_waiting' | 'stop_and_exit' | undefined
  let keptWaiting = false
  // A page without a local profile can never have tasks; a *ready* (or still
  // connecting/erroring) page probes the task list. Only the legal
  // uninitialised state skips the choice and follows the reviewed D1 close.
  const probe: LiveProbe =
    bootState.value === 'uninitialized' ? 'none' : await probeLiveTasks()
  if (
    abortedCloseIds.has(closeRequestId) ||
    closeVerdicts.get(closeRequestId) === 'canceled'
  ) {
    closeVerdicts.set(closeRequestId, 'canceled')
    return 'stayed'
  }
  if (probe !== 'none') {
    const choice = await promptCloseTaskChoice(
      closeRequestId,
      acceptedCloseGeneration.value,
    )
    // Re-check after the choice: the request may have been aborted or replaced
    // while the dialog was open; an old choice never answers an old request.
    if (
      abortedCloseIds.has(closeRequestId) ||
      closeVerdicts.get(closeRequestId) === 'canceled' ||
      activeCloseId.value !== closeRequestId
    ) {
      closeVerdicts.set(closeRequestId, 'canceled')
      return 'stayed'
    }
    if (choice === 'keep_waiting') {
      allow = false
      keptWaiting = true
    } else {
      taskChoice = 'stop_and_exit'
    }
  }
  if (allow) {
    // The host checks its page-write barrier inside complete_close.  Flush
    // the current idle state first; a stale in-flight "busy" update would
    // otherwise cancel an ordinary close and show the wrong notice.
    const barrierReady = await flushPageBusyForClose()
    if (!barrierReady) {
      // A replaced or already canceled request must stay silent.  The
      // current request is explicitly denied through the existing handshake
      // so the host does not keep it pending until its 30-second timeout.
      if (activeCloseId.value !== closeRequestId) return 'stayed'
      if (
        abortedCloseIds.has(closeRequestId) ||
        closeVerdicts.get(closeRequestId) === 'canceled'
      ) {
        closeVerdicts.set(closeRequestId, 'canceled')
        return 'stayed'
      }
      try {
        await runtimeHost()?.api?.complete_close?.({
          close_request_id: closeRequestId,
          allow: false,
        })
      } catch {
        // The explicit deny may be lost; the host timeout still cancels and
        // the page remains unlocked with its content preserved.
      }
      closeVerdicts.set(closeRequestId, 'canceled')
      if (activeCloseId.value !== closeRequestId) return 'stayed'
      if (installRequested.value) {
        installRequested.value = false
        installError.value = '安装已取消：关闭未完成，当前程序未改动'
      }
      releaseCloseFreeze()
      closeCancelNotified.add(closeRequestId)
      ElMessage.warning(
        '关闭前写入状态未确认：本次关闭未执行，当前页面和内容已保留；请稍后重试',
      )
      return 'stayed'
    }
    if (
      abortedCloseIds.has(closeRequestId) ||
      closeVerdicts.get(closeRequestId) === 'canceled'
    ) {
      closeVerdicts.set(closeRequestId, 'canceled')
      return 'stayed'
    }
    if (activeCloseId.value !== closeRequestId) return 'stayed'
  }
  const outcome = await completeCloseWithFallback(
    closeRequestId,
    allow,
    {
      completeClose: (payload) => runtimeHost()?.api?.complete_close?.(payload) ?? Promise.resolve({}),
      queryCloseState: (payload) => runtimeHost()?.api?.get_close_state?.(payload) ?? Promise.resolve({}),
    },
    taskChoice,
  )
  if (activeCloseId.value !== closeRequestId) {
    // The request was already resolved (an explicit cancel/abort
    // notification) or replaced by a newer request while this reply was in
    // flight: a late reply must never revive a terminal close nor touch a
    // newer request (R1).
    closeVerdicts.set(closeRequestId, 'canceled')
    return 'stayed'
  }
  if (outcome === 'closing') {
    // Once the final closing is allowed the page keeps the close freeze:
    // waiting timeouts never unlock editing again (spec §11.3).
    closeFinalAllowed.value = true
    closeVerdicts.set(closeRequestId, 'allowed')
    return 'left'
  }
  if (outcome === 'canceled' || outcome === 'unknown') {
    // An explicit host answer for this request id: stay and unlock.
    closeVerdicts.set(closeRequestId, 'canceled')
    releaseCloseFreeze()
    if (outcome === 'canceled' && keptWaiting) {
      closeCancelNotified.add(closeRequestId)
      ElMessage.info('已选择继续等待：本次关闭已取消，AI 任务继续运行')
    } else if (outcome === 'canceled') {
      // The host usually sends its concrete abort reason on a separate
      // notification. Never claim a generic cancellation first when a real
      // reason (save in flight, live AI task, …) is about to explain it.
      await waitForCloseAbortNotice(closeRequestId)
      if (!closeCancelNotified.has(closeRequestId)) {
        const reason = closeAbortReasons.get(closeRequestId)
        closeCancelNotified.add(closeRequestId)
        ElMessage.warning(
          reason
            ? closeAbortMessage(reason)
            : '关闭未完成：窗口仍打开，当前内容已保留；请稍后重新关闭',
        )
      }
    } else {
      ElMessage.warning(
        '宿主未确认本次关闭请求：已解除关闭锁定，当前内容已保留',
      )
    }
    return 'stayed'
  }
  // pending / unconfirmed (lost reply, failed queries): never treat a
  // communication failure as an explicit unknown. Keep the close-specific
  // freeze and the request id; the aborted notification or a later close
  // attempt resolves it.
  closeVerdicts.set(closeRequestId, 'unresolved')
  ElMessage.warning('关闭状态无法确认：已保持关闭锁定并保留请求，请勿继续编辑；可重新尝试关闭窗口')
  return 'stayed'
}

/**
 * Retire a close request the host replaced with a newer one (R1, §13.3).
 *
 * Only called after the newer id was confirmed as the host's current request,
 * so this request is strictly older: its open handler and coordinator wait
 * become invalid immediately — without depending on the old ``close_aborted``
 * notification or the old bridge reply ever arriving. A retired request stays
 * silent (no allow/deny), never freezes again and never occupies the
 * coordinator; an in-flight save keeps being consumed.
 */
function retireReplacedClose(closeRequestId: string): void {
  cancelCloseChoice(closeRequestId)
  const releasedWait = coordinator.cancelClose(closeRequestId)
  if (releasedWait) {
    closeVerdicts.set(closeRequestId, 'canceled')
  }
  if (releasedWait || openCloseIds.has(closeRequestId)) {
    abortedCloseIds.add(closeRequestId)
  }
}

async function onRequestClose(
  closeRequestId: string,
  generation?: number,
): Promise<void> {
  if (closeFinalAllowed.value) {
    // The window is being destroyed; a late/duplicate request or notification
    // must never override the confirmed final closing.
    return
  }
  if (openCloseIds.has(closeRequestId) || verifyingCloseIds.has(closeRequestId)) {
    return
  }
  if (
    typeof generation === 'number' &&
    generation > 0 &&
    generation <= acceptedCloseGeneration.value
  ) {
    // The host bound this announcement to a generation at or below the one
    // the page already accepted: the request was produced before a newer one
    // that was already confirmed — it can never act (R1 §15.3).
    return
  }
  // Only the host's *current* close request may act or retire other open
  // requests. A delayed notification for an older id — the host already
  // timed it out or moved on — must be detected here instead of being
  // trusted by arrival order (R1 §14.3): ``get_close_state`` answers
  // ``pending`` only for the host's single current request id. Two
  // consecutive answers with the same host generation are required because a
  // lone answer — the second as well — may have been produced before a newer
  // request existed and still be in transit (R1 §15.3).
  verifyingCloseIds.add(closeRequestId)
  let authority: CloseAuthority | null = null
  try {
    authority = await confirmCurrentCloseRequest(closeRequestId, {
      queryCloseState: (payload) =>
        runtimeHost()?.api?.get_close_state?.(payload) ?? Promise.resolve({}),
    })
  } finally {
    verifyingCloseIds.delete(closeRequestId)
  }
  if (!authority) {
    // Stale, already canceled or unconfirmable: stay completely silent.
    // Nothing is retired and nothing is answered — only the host's current
    // request may act, and a communication failure is never an authority.
    abortedCloseIds.delete(closeRequestId)
    return
  }
  if (authority.generation <= acceptedCloseGeneration.value) {
    // A newer request was accepted while this confirmation was still in
    // flight: the answered ``pending`` may itself have been produced before
    // that newer request existed (R1 §15.3). Stay silent.
    abortedCloseIds.delete(closeRequestId)
    return
  }
  if (abortedCloseIds.has(closeRequestId)) {
    // The host authoritatively canceled this id while its confirmation was
    // still in flight: never act for it.
    abortedCloseIds.delete(closeRequestId)
    return
  }
  if (closeFinalAllowed.value) return
  if (openCloseIds.has(closeRequestId)) return
  // The host confirmed this exact generation as its current request: every
  // other open handler and coordinator wait is strictly older, so retire
  // them now — without depending on the old abort notification or the old
  // bridge reply ever arriving (R1 §13.3). Recording the accepted generation
  // first makes every later stale confirmation/announcement inert.
  acceptedCloseGeneration.value = authority.generation
  for (const otherId of [...openCloseIds]) {
    if (otherId !== closeRequestId) retireReplacedClose(otherId)
  }
  const replacedActiveId = activeCloseId.value
  if (replacedActiveId !== null && replacedActiveId !== closeRequestId) {
    retireReplacedClose(replacedActiveId)
    // The host confirmed a new current request, so the previous freeze no
    // longer applies: handle the new request normally.
    releaseCloseFreeze()
  }
  openCloseIds.add(closeRequestId)
  try {
    if (exportBusy.value) {
      // Wait for the native save result first; the host close stays pending
      // (its own timeout keeps running). Only an unresolved save cancels
      // the close attempt explicitly.
      const idle = await waitForExportIdle()
      // A newer request's authority may still be in flight while the save
      // ended here: let its confirmation (and this request's retirement)
      // land before acting; otherwise a replaced request could still slip
      // an allow through (R1 §14.3).
      await waitForCloseVerifications()
      if (abortedCloseIds.has(closeRequestId)) {
        // The host authoritatively canceled this request while the native
        // save was still running: a retired request sends no allow/deny and
        // never freezes (R1, §12.3).
        return
      }
      if (!idle) {
        void runtimeHost()
          ?.api?.complete_close?.({ close_request_id: closeRequestId, allow: false })
          .catch(() => undefined)
        ElMessage.warning('原生保存仍在进行：已取消本次关闭，请稍后再试')
        return
      }
    }
    const outcome = await requestLeave(
      { kind: 'close', closeRequestId },
      () => finishClose(closeRequestId),
    )
    if (outcome !== 'left' && installRequested.value) {
      installRequested.value = false
      installError.value = '安装已取消：关闭未完成，当前程序未改动'
    }
    const verdict = closeVerdicts.get(closeRequestId)
    closeVerdicts.delete(closeRequestId)
    if (outcome === 'left') return
    if (verdict === 'unresolved' || verdict === 'canceled') {
      // Unresolved: the freeze and request id stay; nothing further is sent.
      // Canceled: already released with the explicit host answer (or by the
      // host's abort notification for this exact request id).
      return
    }
    if (abortedCloseIds.has(closeRequestId)) {
      // The abort arrived while this handler was between awaits (e.g. the
      // IME settle or the coordinator wait): send nothing for it.
      return
    }
    // The close never reached an allow (save failure / conflict / indeterminate
    // / another leave busy): release the host's pending request so the page
    // stays interactive.
    try {
      await runtimeHost()?.api?.complete_close?.({
        close_request_id: closeRequestId,
        allow: false,
      })
    } catch {
      // A lost deny response leaves the host request pending; its timeout
      // cancels it and the close stays unallowed either way.
    }
  } finally {
    openCloseIds.delete(closeRequestId)
    abortedCloseIds.delete(closeRequestId)
    closeAbortReasons.delete(closeRequestId)
  }
}

function onCloseAborted(closeRequestId: string, reason: string): void {
  cancelCloseChoice(closeRequestId)
  closeAbortReasons.set(closeRequestId, reason)
  const matchesActive = activeCloseId.value === closeRequestId
  const verifyingAuthority = verifyingCloseIds.has(closeRequestId)
  if (
    installRequested.value &&
    (matchesActive ||
      verifyingAuthority ||
      openCloseIds.has(closeRequestId) ||
      reason === 'timeout' ||
      reason === 'destroy_failed' ||
      reason === 'save_in_flight')
  ) {
    // The host revoked the install authorization for this exact close; a
    // later ordinary close must not revive it.
    installRequested.value = false
    installError.value = `安装已取消（${reason}），当前程序未改动`
    ElMessage.warning(installError.value)
  }
  if (closeFinalAllowed.value && !matchesActive) {
    // A finally allowed closing belongs to its own request: late
    // notifications for ended/replaced requests never touch it (R1).
    return
  }
  if (matchesActive && closeFinalAllowed.value && reason !== 'destroy_failed') {
    // A finally allowed closing is never overridden by a late notification;
    // only a confirmed destroy failure revokes the allow.
    return
  }
  // The host authoritatively canceled this close request: release the
  // coordinator wait bound to it (if it already entered the coordinator) and
  // record the id while its handler is still open, so the pre-coordinator
  // native-save wait is covered too (R1, §12.3). An id still being
  // authority-confirmed is recorded as well (R1 §15.3): its in-flight
  // confirmation must not resurrect after the cancel. An in-flight save is
  // not discarded: it keeps updating the editor; the cancelled leave simply
  // never executes its action.
  const releasedWait = coordinator.cancelClose(closeRequestId)
  const followsHandler = openCloseIds.has(closeRequestId)
  if (releasedWait || matchesActive || followsHandler || verifyingAuthority) {
    abortedCloseIds.add(closeRequestId)
  }
  if (releasedWait) {
    // The pending onRequestClose continuation reads this verdict after the
    // cancelled run settles and never sends an allow/deny for the old id.
    closeVerdicts.set(closeRequestId, 'canceled')
  }
  if (matchesActive) releaseCloseFreeze()
  const newerHandled =
    (activeCloseId.value !== null && activeCloseId.value !== closeRequestId) ||
    [...openCloseIds].some((id) => id !== closeRequestId)
  if (
    (matchesActive || releasedWait || followsHandler)
    && !newerHandled
    && !closeCancelNotified.has(closeRequestId)
  ) {
    // Only tell the user the page is editable again when no newer close
    // request is being handled: a stale notification for an already replaced
    // request must not claim "可以继续编辑" while the new one is in flight.
    // The concrete reason replaces the old raw-code notice.
    closeCancelNotified.add(closeRequestId)
    ElMessage.warning(closeAbortMessage(reason))
  }
}

// --- D3-U U1 update discovery/download -------------------------------------

function clearUpdatePoll(): void {
  if (updatePollTimer !== null) {
    clearTimeout(updatePollTimer)
    updatePollTimer = null
  }
}

function preserveInstallFailure(
  next: UpdateStatus,
  previous: UpdateStatus | null,
): UpdateStatus {
  if (
    !Object.prototype.hasOwnProperty.call(next, 'last_install_failure')
    && previous?.last_install_failure
  ) {
    return {
      ...next,
      last_install_failure: previous.last_install_failure,
    }
  }
  return next
}

function maybePromptInstallFailure(status: UpdateStatus | null): void {
  const failure = effectiveInstallFailure(status)
  if (!failure) return
  if (promptedInstallFailurePlans.has(failure.plan_id)) return
  promptedInstallFailurePlans.add(failure.plan_id)
  // Reuse the existing panel; opening it never starts a download, retry,
  // close or install by itself.
  updateOpen.value = true
}

function applyUpdateStatus(
  next: unknown,
  seq: number,
  promptInstallFailure = true,
): void {
  if (seq !== updateSeq) return
  if (!next || typeof next !== 'object') return
  const merged = preserveInstallFailure(
    next as UpdateStatus,
    updateStatus.value,
  )
  updateStatus.value = merged
  if (promptInstallFailure) maybePromptInstallFailure(merged)
}

function scheduleUpdatePoll(): void {
  clearUpdatePoll()
  // While a channel switch is being committed, this window must not start a
  // poll that could race the host's authoritative switch snapshot.
  if (updateSwitching.value) return
  // Poll while a host operation is in flight even if the panel was closed:
  // a startup check must still be able to prompt when it finishes.
  if (!isUpdateBusy(updateStatus.value)) return
  updatePollTimer = setTimeout(() => {
    updatePollTimer = null
    void refreshUpdateStatus()
  }, 400)
}

async function refreshUpdateStatus(): Promise<number | null> {
  if (updateSwitching.value) return null
  const seq = ++updateSeq
  try {
    const next = await runtimeHost()?.api?.get_update_state?.()
    applyUpdateStatus(next, seq)
    if (seq === updateSeq && updateStartupPending && updateStatus.value?.state === 'available') {
      updateStartupPending = false
      updateOpen.value = true
    }
  } catch {
    // A status read failure must not block the page; keep the last bounded
    // state and let the next poll/manual check retry.
  }
  if (seq === updateSeq) scheduleUpdatePoll()
  return seq === updateSeq ? seq : null
}

async function checkForUpdate(manual: boolean, showPanel = manual): Promise<void> {
  if (manual && showPanel) updateOpen.value = true
  if (updateOperationBusy.value || isUpdateBusy(updateStatus.value)) return
  if (!manual) updateStartupPending = true
  updateChecking.value = true
  const seq = ++updateSeq
  try {
    const next = await runtimeHost()?.api?.check_for_update?.()
    if (seq !== updateSeq) return
    // A Settings-tab check stays in that tab: it never opens the shared
    // dialog.  An explicit top/Workbench entry and startup discovery keep the
    // original prompt behavior.
    applyUpdateStatus(next, seq, showPanel || !manual)
    if (manual ? showPanel : updateStatus.value?.state === 'available') {
      updateOpen.value = true
      updateStartupPending = false
    } else if (updateStatus.value?.state !== 'checking') {
      updateStartupPending = false
    }
  } catch {
    if (seq !== updateSeq) return
    updateStartupPending = false
    // A network/check failure must not hide a local failed-install digest.
    // Read the host's local snapshot once; if that also fails, keep the last
    // bounded status rather than inventing a fresh one.
    let local: UpdateStatus | null = null
    try {
      const raw = await runtimeHost()?.api?.get_update_state?.()
      if (raw && typeof raw === 'object') local = raw as UpdateStatus
    } catch {
      local = null
    }
    if (seq !== updateSeq) return
    const base = preserveInstallFailure(
      local ?? updateStatus.value ?? ({} as UpdateStatus),
      updateStatus.value,
    )
    updateStatus.value = {
      ...base,
      state: 'failed',
      reason: 'UPDATE_CHECK_FAILED',
      error_code: 'UPDATE_CHECK_FAILED',
      error_message: '检查更新失败',
      install_available: false,
    } as UpdateStatus
    if (showPanel || !manual) {
      maybePromptInstallFailure(updateStatus.value)
      updateOpen.value = true
    }
  } finally {
    updateChecking.value = false
  }
  if (seq === updateSeq) scheduleUpdatePoll()
}

function openUpdateManual(): void {
  updateOpen.value = true
  maybePromptInstallFailure(updateStatus.value)
  if (updateStatus.value?.state === 'idle' || updateStatus.value === null) {
    void checkForUpdate(true)
  } else {
    void refreshUpdateStatus()
  }
}

/**
 * The dedicated Settings tab always performs a real remote check, even when
 * the last local snapshot said up-to-date/failed, and renders the result in
 * that tab instead of opening the shared dialog.
 */
function checkForUpdateFromSettings(): void {
  void checkForUpdate(true, false)
}

/**
 * Read the authoritative local status before starting network discovery. The
 * local failed-install digest must become visible even when discovery later
 * returns an ordinary failed object (without a digest) or never completes.
 */
async function startupUpdateRecovery(): Promise<void> {
  let localSeq: number | null = null
  try {
    localSeq = await refreshUpdateStatus()
  } catch {
    localSeq = null
  }
  // Do not start a stale startup discovery after unmount or after a newer
  // manual/channel operation has superseded the local read.
  if (!pageBusyAlive) return
  if (localSeq === null || updateSeq !== localSeq) return
  void checkForUpdate(false)
}

async function downloadUpdate(): Promise<void> {
  if (updateOperationBusy.value) return
  const seq = ++updateSeq
  try {
    const next = await runtimeHost()?.api?.start_update_download?.()
    applyUpdateStatus(next, seq)
  } catch {
    if (seq !== updateSeq) return
    // The manager returns bounded failure states; a bridge fault stays a
    // generic failure without pretending a download started.
    updateStatus.value = {
      ...(updateStatus.value ?? {}),
      state: 'failed',
      reason: 'UPDATE_DOWNLOAD_FAILED',
      error_code: 'UPDATE_DOWNLOAD_FAILED',
      error_message: '下载更新失败',
      install_available: false,
    } as UpdateStatus
    maybePromptInstallFailure(updateStatus.value)
  }
  if (seq === updateSeq) scheduleUpdatePoll()
}

async function cancelUpdate(): Promise<void> {
  const seq = ++updateSeq
  try {
    const next = await runtimeHost()?.api?.cancel_update_download?.()
    applyUpdateStatus(next, seq)
  } catch {
    // Keep the current state; the host timeout/cancel path remains bounded.
  }
  if (seq === updateSeq) scheduleUpdatePoll()
}

function retryUpdate(): void {
  void checkForUpdate(true)
}

async function switchUpdateChannel(channel: UpdateChannel): Promise<void> {
  if (updateOperationBusy.value || isUpdateBusy(updateStatus.value)) return
  // This is set synchronously before the first await: every check, download,
  // install and second switch entry observes the commit in progress even if
  // the synthetic host resolves replies out of order.
  updateSwitching.value = true
  const seq = ++updateSeq
  try {
    const next = await runtimeHost()?.api?.set_update_channel?.(channel)
    if (seq !== updateSeq) return
    applyUpdateStatus(next, seq)
    updateStartupPending = false
  } catch {
    if (seq !== updateSeq) return
    // The host may already have committed the switch even though the bridge
    // reply was lost. Re-read its authoritative snapshot before showing the
    // old channel as current.
    let actual: unknown = null
    try {
      actual = await runtimeHost()?.api?.get_update_state?.()
    } catch {
      actual = null
    }
    if (seq !== updateSeq) return
    updateStartupPending = false
    const actualStatus = (
      actual
      && typeof actual === 'object'
      && typeof (actual as { state?: unknown }).state === 'string'
    )
      ? (actual as UpdateStatus)
      : null
    if (actualStatus) {
      // The host supplied its authoritative state. If it confirms the new
      // channel, show it without a stale "switch failed" notice. If it is the
      // exact old state (or an explicit failure), show the real state and let
      // normal actions resume.
      updateStatus.value = (
        actualStatus.check_channel === channel
        || actualStatus.state === 'failed'
      )
        ? actualStatus
        : ({
            ...actualStatus,
            channel_switch_error: 'UPDATE_CHANNEL_SWITCH_FAILED',
          } as UpdateStatus)
    } else {
      // Both the commit reply and the follow-up read were lost. Do not keep
      // showing the pre-switch target or allow download/install/switch on an
      // unknown host channel. The panel offers read-only refresh/recheck.
      const previous = updateStatus.value
      updateStatus.value = {
        ...(previous ?? ({} as UpdateStatus)),
        state: 'switch_unknown',
        reason: 'UPDATE_CHANNEL_SWITCH_UNKNOWN',
        target: null,
        progress: { downloaded: 0, total: 0, percent: 0 },
        release_notes: '',
        error_code: 'UPDATE_CHANNEL_SWITCH_UNKNOWN',
        error_message: null,
        install_available: false,
        download_available: false,
        download_id: null,
        channel_switch_available: false,
        channel_switch_error: 'UPDATE_CHANNEL_SWITCH_UNKNOWN',
      } as UpdateStatus
    }
  } finally {
    updateSwitching.value = false
  }
  maybePromptInstallFailure(updateStatus.value)
  if (seq === updateSeq) scheduleUpdatePoll()
}

async function installUpdate(): Promise<void> {
  if (updateOperationBusy.value || installRequested.value) return
  installError.value = ''
  installRequested.value = true
  try {
    const result = await runtimeHost()?.api?.install_update?.()
    if (!result || result.accepted !== true) {
      installRequested.value = false
      installError.value = result?.reason ?? 'UPDATE_INSTALL_FAILED'
      ElMessage.warning('安装未能开始；当前程序和数据未改动')
      return
    }
    updateOpen.value = false
    // The host now requests the normal window close. The close/leave
    // coordinator performs the usual save, IME, draft and AI checks.
  } catch {
    installRequested.value = false
    installError.value = 'UPDATE_INSTALL_FAILED'
    ElMessage.warning('安装请求失败；当前程序和数据未改动')
  }
}


// P2a: in-memory draft scope per VERIFIED identity context.  Never persisted
// to browser storage; never rendered while the identity is not verified.
const webDrafts = new Map<string, string>()

// --- P2a round 3/5: optional cold-open recovery (capability-gated) ----------
/** Current server-verified grant; memory only (slot + raw key), never rendered. */
const webRecovery = ref<WebRecoveryGrant | null>(null)
type WebSealState = 'off' | 'idle' | 'sealing' | 'sealed' | 'restoring' | 'failed' | 'conflict'
const webSealState = ref<WebSealState>('off')
/** Pending submitted-but-answer-unknown operation (kept, never auto re-sent). */
const webSubmittedOp = ref<WebOpSubmission | null>(null)
const webOpNoInput = ref('')
const webBaselineInput = ref(1)
type WebReceipt = { status: 'matched' | 'unknown' | 'conflict' | 'not_found'; result_version?: number }
const webReceipt = ref<WebReceipt | null>(null)
const webRecoveryError = ref(false)
const webRestoreOffered = ref(false)
let webRestorePayload: WebRecoveryPayload | null = null
/** The stored record offered by the explicit restore action (round 5). */
let webRestoreRecord: { rid: string; raw: string; slot: string } | null = null
/** OUR OWN sealed record per identity: the full record shape (draft + op
 *  number + baseline + submitted) plus its record id, the RAW envelope bytes
 *  we wrote or observed and its slot.  Coverage claims, ownership and the
 *  pre-leave live check all use this — equal draft TEXT alone is never proof. */
interface WebSealedRecord {
  rid: string
  draft: string
  opNo: string
  baseline: number
  submitted: boolean
  raw: string
  slot: string
}
const webSealedRecords = new Map<string, WebSealedRecord>()
/** Per-identity unresolved SUBMITTED operation (in memory only): a peer
 *  change, identity switch or re-verify never loses the pending op number
 *  (and never re-sends it — lookups stay GET-only). */
const webPendingOps = new Map<string, WebOpSubmission>()
/** Last observed raw envelope string of OUR OWN record (overwrite token). */
let webEnvelopeRaw: string | null = null
let webSealTimer: ReturnType<typeof setTimeout> | null = null
let webSealSeq = 0
/** Bumped on EVERY session application/hide: async seal/submit/lookup/decrypt
 *  paths capture it and abort after any await when the world moved on. */
let webEpoch = 0
/** Recovery authorization expiry timer (absolute epoch ms, round 5). */
let webExpiryTimer: ReturnType<typeof setTimeout> | null = null
/** True while a submit is validating/sealing/sending: double-clicks and
 *  concurrent submits are refused; the draft and op stay immutable. */
const webSubmitInFlight = ref(false)
/** True while a manual lost-answer lookup is in flight (serialises queries). */
const webLookupInFlight = ref(false)
const webMatchedReceipt = ref(false)
const webPendingUnsent = computed(() => (webSubmittedOp.value !== null || webMatchedReceipt.value || webDraft.value === '' ? 0 : 1))
const webPendingLost = computed(() => (webSubmittedOp.value !== null ? 1 : 0))
/** Per-identity manual op-number/baseline memory (in memory only): switching
 *  to another identity and back keeps the unsealed draft AND its original op. */
const webDraftOps = new Map<string, { opNo: string; baseline: number }>()
/** Identities whose in-memory input is PROTECTED (under a sealed recovery
 *  authorization): it must NEVER be refilled from webDrafts before the
 *  recovery authorization AND key have been verified — and never under a
 *  different slot.  Pure in-memory drafts that never had the capability stay
 *  unprotected and keep the round-2 in-page refill behaviour. */
const webProtectedKeys = new Set<string>()
/** The recovery slot a protected identity's input belongs to (memory only). */
const webKeySlots = new Map<string, string>()
/** Temporary (public computer) drafts: page memory only and kept APART from
 *  the normal webDrafts, so temporary input is never carried into normal mode
 *  nor auto-persisted, and normal drafts never leak into temporary mode. */
const webTempDrafts = new Map<string, string>()
const webTempOps = new Map<string, { opNo: string; baseline: number }>()
function webMarkProtected(key: string, slot: string): void {
  if (!key) return
  webProtectedKeys.add(key)
  if (slot) webKeySlots.set(key, slot)
}
/** TWO (or more) independently staged drafts found for this domain on cold
 *  open: the teacher explicitly keeps one or saves a copy; nothing is adopted,
 *  merged or overwritten silently. */
type WebChooserDraft = {
  rid: string
  raw: string
  draft: string
  opNo: string
  baseline: number
  submitted: boolean
  content_fp: string
}
const webChooserDrafts = ref<WebChooserDraft[]>([])
/** Some stored records could not be verified (wrong key / corrupt): kept. */
const webUnreadableRecords = ref(false)
/** Normal key rotation did not finish: old record kept untouched. */
const webRotationNote = ref(false)
/** Fixed notice after an explicit save-as action. */
const webSaveAsNotice = ref('')
/** Temporary (public computer) use: never staged on this device.  In memory
 *  only; can also be requested from the very first load (web.html?temporary=1). */
function webTemporaryEntryRequested(): boolean {
  try {
    const loc = (window as unknown as { location?: { search?: unknown } }).location
    const search = typeof loc?.search === 'string' ? loc.search : ''
    if (search === '') return false
    const query = search.startsWith('?') ? search.slice(1) : search
    return query.split('&').some((part) => part === 'temporary=1')
  } catch {
    return false
  }
}
const webTemporaryMode = ref(webTemporaryEntryRequested())
const garden = useGarden(webTemporaryMode.value)
const gardenUi = garden.ui
const webDaily = garden.daily.ui
const gardenLabels = {
  unsaved: '尚未保存', staged: '草稿已暂存到本设备', saving: '正在保存',
  unconfirmed: '保存结果待确认', saved: '已保存到园所服务器',
}
const webTemporaryNotice = ref('')
/** The fixed notice must match the ACTUAL capability/mode. */
const webLossNote = computed(() => (webTemporaryMode.value
  ? '临时使用：输入只留在本页，不暂存到本设备；关闭、刷新或崩溃后不会恢复，请自行保存。'
  : webRecovery.value
    ? '本页待核输入自动密封保存（仅密文，重验同一身份后可恢复）；正文无服务端备份，密封完成前强制退出、崩溃或确认离开仍可能丢失。'
    : '本页未保存：输入仅保存在当前页面内存，不写入存储也不上传；强制退出、崩溃或确认离开后可能丢失，重开不会恢复。'))
const webDraftLabel = computed(() => (webTemporaryMode.value
  ? '本机草稿（临时使用：输入只留在本页，不暂存本设备）'
  : webRecovery.value
    ? '本机草稿（自动密封保存，重验同一身份后可恢复，不上传正文）'
    : '本机草稿（仅当前已核验身份的本页内存，不上传）'))
const webDraftPlaceholder = computed(() => (webTemporaryMode.value
  ? '临时使用：输入只留在本页，关闭或刷新后不会恢复'
  : webRecovery.value
    ? '输入自动密封保存（仅密文）；失败或撤销时隐藏，切回同一身份可恢复'
    : '输入仅保存在当前已核验身份的本页内存；失败或撤销时隐藏，切回同一身份可恢复'))
// Op-number/baseline changes are handled ONLY by the manual input handlers
// (updateWebOpNo/updateWebBaseline below).  Programmatic fills during recovery
// (webRecoveryOnReady / webShowUnverified / restoreWebDraft assign the refs
// directly) must NEVER schedule an auto-seal: after a matched GET a stray
// 250ms timer would re-seal submitted=false, and the next cold open would
// wrongly restore the operation as unsent instead of querying by its number.
const webContext = ref('')
// True between pagehide and a persisted pageshow re-verify: no identity or
// draft text may be shown and no in-flight answer may be applied while hidden.
let webPageHidden = false

/** Collision-free canonical key: full identity + date + both generations. */
function webCanonicalKey(id: WebIdentity): string {
  return webDomainKey(id)
}

function webOriginTrusted(): boolean {
  const loc = (window as unknown as {
    location?: { protocol?: string; hostname?: string }
  }).location
  // Node harnesses without a location object skip the browser origin gate.
  if (!loc || typeof loc.protocol !== 'string' || loc.protocol === '') return true
  if (loc.protocol === 'https:') return true
  if (loc.protocol === 'http:') {
    const h = loc.hostname
    return h === '127.0.0.1' || h === 'localhost' || h === '::1' || h === '[::1]'
  }
  return false
}

function clearWebExpiryTimer(): void {
  if (webExpiryTimer !== null) {
    clearTimeout(webExpiryTimer)
    webExpiryTimer = null
  }
}

/** Absolute expiry: a grant is active only strictly before expiresAt. */
function webGrantActive(grant: WebRecoveryGrant | null | undefined): boolean {
  return grant !== null && grant !== undefined && Date.now() < grant.expiresAt
}

/** Arm the expiry timer for THIS session epoch; firing locks the page (hide +
 *  drop the key, keep ciphertext); a later epoch makes the timer inert. */
function armWebExpiry(grant: WebRecoveryGrant, epoch: number): void {
  clearWebExpiryTimer()
  const arm = (): void => {
    const remaining = grant.expiresAt - Date.now()
    if (remaining <= 0) {
      if (epoch === webEpoch) webShowUnverified('expired', 'WEB_RECOVERY_EXPIRED')
      return
    }
    const timer = setTimeout(() => {
      webExpiryTimer = null
      if (epoch !== webEpoch) return
      if (Date.now() >= grant.expiresAt) webShowUnverified('expired', 'WEB_RECOVERY_EXPIRED')
      else arm()
    }, Math.min(remaining, 0x7fffffff))
    // Node test harnesses mount many pages without unmounting: only this
    // long-lived expiry timer is optionally unref'd so it never keeps the
    // test process alive.  Browsers return a number (no unref) and real
    // expiry still fires normally while the event loop is active.
    const maybeUnref = timer as unknown as { unref?: () => void }
    if (typeof maybeUnref.unref === 'function') maybeUnref.unref()
    webExpiryTimer = timer
  }
  arm()
}

/** Re-check the current grant's expiry before any seal / submit / lookup step. */
function webEnsureGrant(): boolean {
  const grant = webRecovery.value
  if (!grant) return false
  if (Date.now() >= grant.expiresAt) {
    webShowUnverified('expired', 'WEB_RECOVERY_EXPIRED')
    return false
  }
  return true
}

/** Five save prompts (fixed): 尚未保存 / 草稿已暂存到本设备 / 正在保存 /
 *  保存结果待确认 / 已保存到园所服务器.  The last one requires a formal
 *  server confirmation matching the current BODY version — the synthetic
 *  service only ever confirms a fingerprint receipt, so 'saved' is never
 *  produced here (a matched fingerprint receipt must not claim it). */
function webSaveState(): 'unsaved' | 'staged' | 'saving' | 'unconfirmed' | 'saved' {
  // Read the tracked refs (seal state / draft / pending / in-flight / mode /
  // receipt) so the template binding re-evaluates whenever the UI state moves.
  const sealState = webSealState.value
  if (webTemporaryMode.value) return 'unsaved'
  if (webState.value !== 'ready' || !webContext.value) return 'unsaved'
  if (webSubmitInFlight.value) return 'saving'
  if (webSubmittedOp.value !== null) return 'unconfirmed'
  const draft = webDraft.value
  if (draft !== '' && sealState !== 'off' && webDraftCovered(webContext.value, draft)) return 'staged'
  return 'unsaved'
}

function webSaveStateLabel(): string {
  switch (webSaveState()) {
    case 'saved': return '已保存到园所服务器'
    case 'unconfirmed': return '保存结果待确认'
    case 'saving': return '正在保存'
    case 'staged': return '草稿已暂存到本设备'
    default: return '尚未保存'
  }
}

/** Explicit local "exit this page & lock" — hides everything and drops the
 *  in-memory key at once.  It never calls the server (does NOT pretend to log
 *  out the server session); re-verifying the same identity recovers. */
function lockWebPage(): void {
  if (!webRuntime) return
  webShowUnverified('locked', 'WEB_PAGE_LOCKED')
}

/** Temporary (public computer) mode switch.  Never deletes any staged record;
 *  refuses to carry a restored/visible draft; switching back re-verifies. */
function updateWebTemporary(event: Event): void {
  const target = event.target as HTMLInputElement | null
  const want = target?.checked === true
  if (want === webTemporaryMode.value) return
  if (!want) {
    // Leaving temporary mode with ANY unsaved temporary input (including
    // drafts of identities switched away from) requires an explicit,
    // UP-FRONT confirmation; nothing is cleared before the user agrees.
    // The prompt never reveals draft content.  Cancel or a missing/throwing
    // confirm capability keeps temporary mode and every input intact.
    const hasTempDrafts = webTempDrafts.size > 0
    if (hasTempDrafts) {
      const confirmFn = typeof window !== 'undefined'
        ? (window as unknown as { confirm?: unknown }).confirm
        : undefined
      if (typeof confirmFn !== 'function') {
        webTemporaryNotice.value = '无法确认是否放弃临时输入：当前仍为临时使用，本页临时输入保持不变（仍未暂存）。'
        if (target) target.checked = true
        return
      }
      let agreed = false
      try {
        agreed = (confirmFn as (this: unknown, message?: string) => boolean).call(
          window,
          '临时使用中还有未保存的临时输入（可能包含切换身份前的其他输入）。退出将放弃这些输入，且不会带入常用模式或自动暂存。确定放弃并退出吗？',
        ) === true
      } catch {
        agreed = false
      }
      if (!agreed) {
        webTemporaryNotice.value = '已取消退出临时使用：本页临时输入保持不变（仍未暂存）。'
        if (target) target.checked = true
        return
      }
    }
    // Leaving temporary mode: temporary drafts are NEVER carried into normal
    // mode and NEVER auto-persisted (they live only in webTempDrafts); the
    // normal per-identity memory stays untouched and protected as before.
    webTemporaryMode.value = false
    webTempDrafts.clear()
    webTempOps.clear()
    webTemporaryNotice.value = hasTempDrafts
      ? '已退出临时使用：临时期间输入的正文不会带入常用模式，也不会自动暂存（常用模式原有未提交输入保持不变）。'
      : ''
    webShowUnverified('connecting', '')
    if (webRuntime && webOriginTrusted()) void recheckWebSession()
    return
  }
  if (webDraft.value !== '' || webDrafts.get(webContext.value ?? '') !== undefined || webSubmittedOp.value !== null || webSubmitInFlight.value || webLookupInFlight.value) {
    webTemporaryNotice.value = '无法切换临时使用：本页已有输入或待核操作。清空编辑区会删除本页已暂存的密文，请勿为此清空；请在新页面使用 /web.html?temporary=1 进入临时使用（本页已暂存的原稿保留）。'
    if (target) target.checked = false
    return
  }
  webTemporaryMode.value = true
  webTemporaryNotice.value = ''
  webShowUnverified('connecting', '')
  if (webRuntime && webOriginTrusted()) void recheckWebSession()
}

function webShowUnverified(status: WebUiState, code: string): void {
  // Not verified / locked: never render or leak the previous identity/input.
  // The previous pending op / op-no / baseline / recovery view state are
  // cleared too (the sealed records remain the durable source for the SAME
  // domain; in-memory per-identity drafts stay for the same identity's return).
  webEpoch += 1
  clearWebExpiryTimer()
  if (webSealTimer !== null) {
    clearTimeout(webSealTimer)
    webSealTimer = null
  }
  webIdentity.value = null
  webContext.value = ''
  webDraft.value = ''
  webState.value = status
  webErrorCode.value = code
  webRecovery.value = null
  webSealState.value = 'off'
  webReceipt.value = null
  webRecoveryError.value = false
  webRestoreOffered.value = false
  webRestorePayload = null
  webRestoreRecord = null
  webSubmittedOp.value = null
  webMatchedReceipt.value = false
  webChooserDrafts.value = []
  webUnreadableRecords.value = false
  webRotationNote.value = false
  webSaveAsNotice.value = ''
  webOpNoInput.value = ''
  webBaselineInput.value = 1
}

function applyWebSession(result: WebSessionResult): void {
  if (result.status === 'stale') return
  if (webPageHidden) return
  webEpoch += 1
  clearWebExpiryTimer()
  if (result.status === 'ready') {
    const identity = result.identity
    if (!identity) {
      webShowUnverified('invalid', 'WEB_SESSION_INVALID')
      return
    }
    const key = webCanonicalKey(identity)
    const previousKey = webContext.value
    const domainSwitched = previousKey !== '' && previousKey !== key
    if (domainSwitched) {
      // Switching to ANOTHER identity must not leak the old domain's pending
      // op, op-no, baseline or restore offer (its own slot keeps them).
      if (webSealTimer !== null) {
        clearTimeout(webSealTimer)
        webSealTimer = null
      }
      webSubmittedOp.value = null
      webMatchedReceipt.value = false
      webOpNoInput.value = ''
      webBaselineInput.value = 1
      webRestoreOffered.value = false
      webRestorePayload = null
      webRestoreRecord = null
    }
    webIdentity.value = identity
    webContext.value = key
    webErrorCode.value = ''
    webReceipt.value = null
    webRecoveryError.value = false
    webRestoreOffered.value = false
    webRestorePayload = null
    webRestoreRecord = null
    webChooserDrafts.value = []
    webUnreadableRecords.value = false
    webRotationNote.value = false
    webSaveAsNotice.value = ''
    webState.value = 'ready'
    // An explicitly invalid or already-expired authorization locks FIRST —
    // even for the temporary entry (temporary must not falsely show under an
    // expired authorization).
    if (result.recoveryBlocked) {
      webShowUnverified('expired', result.recoveryBlocked === 'expired' ? 'WEB_RECOVERY_EXPIRED' : 'WEB_RECOVERY_INVALID')
      return
    }
    // Temporary mode: zero storage, zero locks, zero retained draft — never
    // receive or use any recovery grant; drafts live in their OWN page-memory
    // map (normal drafts are neither carried in nor auto-persisted).
    if (webTemporaryMode.value) {
      webDraft.value = webTempDrafts.get(key) ?? ''
      const tOp = webTempOps.get(key)
      webOpNoInput.value = tOp ? tOp.opNo : ''
      webBaselineInput.value = tOp ? tOp.baseline : 1
      webRecovery.value = null
      webSealState.value = 'off'
      return
    }
    // Protected input (typed/restored under a recovery authorization) is NOT
    // refilled from webDrafts here: it is shown again ONLY after the grant AND
    // key have been verified inside webRecoveryOnReady (same slot).  Pure
    // in-memory drafts (never had the capability) keep the round-2 refill.
    const protectedKey = webProtectedKeys.has(key)
    if (protectedKey) {
      webDraft.value = ''
      webOpNoInput.value = ''
      webBaselineInput.value = 1
    } else {
      // Switching back to the SAME verified identity restores its own
      // pure-memory unconfirmed input; any other person/date/generation sees
      // only its own (usually empty) scope — never the previous context's.
      webDraft.value = webDrafts.get(key) ?? ''
      const memOp = webDraftOps.get(key)
      webOpNoInput.value = memOp ? memOp.opNo : ''
      webBaselineInput.value = memOp ? memOp.baseline : 1
    }
    const grant = result.recovery ?? null
    webRecovery.value = grant
    if (!grant) {
      // Capability absent: round-2 behaviour exactly — no storage access, no
      // recovery UI, zero extra requests.  Protected input stays HIDDEN (and
      // kept in memory) until a valid authorization is obtained again.
      webSealState.value = 'off'
    } else {
      armWebExpiry(grant, webEpoch)
      void webRecoveryOnReady(grant, identity)
    }
    return
  }
  // unauthenticated / rejected / revoked / unknown / invalid: unverified view;
  // the per-identity drafts stay in memory only, for the same identity's return.
  webShowUnverified(result.status, result.code ?? '')
}

function updateWebDraft(event: Event): void {
  const target = event.target as HTMLTextAreaElement | null
  const value = target?.value ?? ''
  if (webState.value !== 'ready' || !webContext.value) return
  // While a submit is in flight or the op is pending (answer unknown), the
  // original draft and number are immutable.
  if (webSubmitInFlight.value || webSubmittedOp.value !== null) return
  if (webTemporaryMode.value) {
    // Temporary mode: page memory only, kept apart from the normal maps.
    webDraft.value = value
    if (value === '') webTempDrafts.delete(webContext.value)
    else webTempDrafts.set(webContext.value, value)
    return
  }
  webDraft.value = value
  if (value === '') {
    webDrafts.delete(webContext.value)
    webDraftOps.delete(webContext.value)
  } else {
    webDrafts.set(webContext.value, value)
  }
  // Any input made while a recovery grant is active is PROTECTED input: it
  // is only shown again after a verified recovery authorization (same slot).
  if (webRecovery.value) webMarkProtected(webContext.value, webRecovery.value.slot)
  // New input ends the matched state (a fresh, unprotected edit) and clears
  // the stale receipt; it immediately invalidates the landed (落稳) state,
  // and the async auto-seal re-lands it observably.
  webMatchedReceipt.value = false
  webReceipt.value = null
  if (webRecovery.value && !webRecoveryError.value && webSealState.value !== 'restoring') webSealState.value = 'sealing'
  scheduleWebAutoSeal()
}

/** Remember the CURRENT identity's manual op-number/baseline (memory only). */
function rememberWebDraftOp(): void {
  if (!webContext.value) return
  webDraftOps.set(webContext.value, { opNo: webOpNoInput.value, baseline: webBaselineInput.value })
}

/** MANUAL op-number edit only (an input event — never a programmatic
 *  recovery fill): ends the matched state, clears the stale receipt and
 *  re-seals the envelope with the new number. */
function updateWebOpNo(event: Event): void {
  if (webSubmitInFlight.value || webSubmittedOp.value !== null) return
  const target = event.target as HTMLInputElement | null
  webOpNoInput.value = target?.value ?? ''
  if (webTemporaryMode.value) {
    if (webContext.value) webTempOps.set(webContext.value, { opNo: webOpNoInput.value, baseline: webBaselineInput.value })
    return
  }
  if (webRecovery.value) webMarkProtected(webContext.value, webRecovery.value.slot)
  rememberWebDraftOp()
  webMatchedReceipt.value = false
  webReceipt.value = null
  scheduleWebAutoSeal()
}

/** MANUAL baseline edit only (an input event — never a programmatic recovery
 *  fill); invalid input falls back to 1. */
function updateWebBaseline(event: Event): void {
  if (webSubmitInFlight.value || webSubmittedOp.value !== null) return
  const target = event.target as HTMLInputElement | null
  const n = Number(target?.value ?? '')
  webBaselineInput.value = Number.isSafeInteger(n) && n >= 1 ? n : 1
  if (webTemporaryMode.value) {
    if (webContext.value) webTempOps.set(webContext.value, { opNo: webOpNoInput.value, baseline: webBaselineInput.value })
    return
  }
  if (webRecovery.value) webMarkProtected(webContext.value, webRecovery.value.slot)
  rememberWebDraftOp()
  webMatchedReceipt.value = false
  webReceipt.value = null
  scheduleWebAutoSeal()
}

// --- P2a round 3: cold-open recovery (auto-seal, submit, lookup, restore) ---

function webOrigin(): string {
  const loc = (window as unknown as { location?: { origin?: string } }).location
  return typeof loc?.origin === 'string' ? loc.origin : ''
}

/** Test/observability hook: the active slot's envelope raw has been observed. */
function webEnvelopeObserved(): boolean {
  return webEnvelopeRaw !== null
}

function scheduleWebAutoSeal(): void {
  if (!webRecovery.value || webState.value !== 'ready') return
  if (webTemporaryMode.value) return
  // Never race the submit's pre-POST seal for the envelope.
  if (webSubmitInFlight.value) return
  if (!webGrantActive(webRecovery.value)) return
  if (webSealTimer !== null) clearTimeout(webSealTimer)
  webSealTimer = setTimeout(() => {
    webSealTimer = null
    void sealWebDraftNow()
  }, 250)
}

/** Seal the current draft into OUR OWN record (or a fresh independent record). */
async function sealWebDraftNow(): Promise<void> {
  if (!webRecovery.value || webState.value !== 'ready' || !webIdentity.value) return
  if (webTemporaryMode.value) return
  // Wrong key / tamper / storage failure: the stored records are KEPT and
  // continued input must never auto-overwrite them.
  if (webRecoveryError.value) {
    webSealState.value = 'failed'
    return
  }
  // While a cold-open decrypt (恢复解封) is still in flight the records are
  // untouchable: a racing seal must never overwrite a record not yet verified.
  if (webSealState.value === 'restoring') return
  const grant = webRecovery.value
  const identity = webIdentity.value
  const origin = webOrigin()
  const key = webContext.value
  if (!origin) {
    webSealState.value = 'failed'
    return
  }
  if (!webGrantActive(grant)) {
    webShowUnverified('expired', 'WEB_RECOVERY_EXPIRED')
    return
  }
  // In-lock authorization/epoch/seq/expiry re-check (passed to the locked
  // commit): identity switch, revoke, expiry, hide or newer seal while the
  // caller WAITED for the lock => 'stale', nothing read or written.
  const stillValid = (epoch: number, seq: number): boolean => (
    epoch === webEpoch
    && seq === webSealSeq
    && webState.value === 'ready'
    && webIdentity.value !== null
    && webRecovery.value?.slot === grant.slot
    && webContext.value === key
    && !webRecoveryError.value
    && !webTemporaryMode.value
    && Date.now() < grant.expiresAt
  )
  // An emptied draft: verify-remove ONLY our own record (never others').
  if (webDraft.value === '') {
    const seq = ++webSealSeq
    const epoch = webEpoch
    const rec = webSealedRecords.get(key)
    webSealedRecords.delete(key)
    if (webContext.value === key) webEnvelopeRaw = null
    if (rec) {
      const res = await removeRecoveryEnvelope(grant.slot, rec.rid, rec.raw, () => stillValid(epoch, seq))
      if (epoch !== webEpoch || seq !== webSealSeq) return
      if (res === 'ok' || res === 'conflict' || res === 'contended') {
        // 'conflict'/'contended': our record was changed by another page or
        // is owned by another active writer — never remove it; keep it as is.
        webSealState.value = 'idle'
        return
      }
      if (res === 'unavailable') {
        webSealState.value = 'failed'
        return
      }
      return // 'stale'
    }
    webSealState.value = 'idle'
    return
  }
  const seq = ++webSealSeq
  const epoch = webEpoch
  const draft = webDraft.value
  const submitted = webSubmittedOp.value
  const opNo = submitted ? submitted.op_no : (validWebOpNo(webOpNoInput.value) ? webOpNoInput.value : '')
  const baseline = submitted ? submitted.baseline : (Number.isSafeInteger(webBaselineInput.value) && webBaselineInput.value >= 1 ? webBaselineInput.value : 1)
  webSealState.value = 'sealing'
  const content_fp = await sha256Hex(draft)
  // Ticket/generation/expiry check after EVERY await.
  if (epoch !== webEpoch || seq !== webSealSeq) return
  if (webTemporaryMode.value) return
  if (!webGrantActive(grant)) {
    if (epoch === webEpoch) webShowUnverified('expired', 'WEB_RECOVERY_EXPIRED')
    return
  }
  const payload: WebRecoveryPayload = { draft, op_no: opNo, baseline, content_fp, submitted: submitted !== null }
  const envelope = await sealRecoveryPayload(grant, origin, identity, payload)
  if (seq !== webSealSeq || epoch !== webEpoch) return
  if (!envelope) {
    webSealState.value = 'failed'
    return
  }
  const rawNext = JSON.stringify(envelope)
  let forceFresh = false
  // 1) Our own record first: expectedRaw is the raw captured BEFORE waiting
  //    for the lock (a storage event never changes this expectation).  The
  //    runtime first takes a per-record writer-ownership lock derived from the
  //    SAME original record: a concurrent page gets 'contended' WITHOUT
  //    trusting its stale cached bytes, and lands independently below.
  const rec = webSealedRecords.get(key)
  if (rec) {
    const expectedRaw = rec.raw
    const res = await writeRecoveryEnvelope(grant.slot, rec.rid, envelope, expectedRaw, () => stillValid(epoch, seq))
    if (epoch !== webEpoch || seq !== webSealSeq) return
    if (res === 'ok') {
      webSealedRecords.set(key, { rid: rec.rid, draft, opNo, baseline, submitted: submitted !== null, raw: rawNext, slot: grant.slot })
      if (webContext.value === key) webEnvelopeRaw = rawNext
      webMarkProtected(key, grant.slot)
      webChooserDrafts.value = []
      webSealState.value = 'sealed'
      return
    }
    if (res === 'stale') return
    if (res === 'unavailable') {
      webSealState.value = 'failed'
      return
    }
    // 'conflict'/'contended': another page updated/removed/owns our record —
    // NEVER overwrite or delete it: drop stale ownership and land the draft
    // as a NEW INDEPENDENT (fresh rid, expected null) record below.
    webSealedRecords.delete(key)
    if (webContext.value === key) webEnvelopeRaw = null
    forceFresh = true
  }
  // 2) No own record (first seal, or our record was taken): try the BASE
  //    record only when it is currently absent; otherwise a fresh random rid.
  //    A contended/conflicted writer always uses a fresh rid so it can never
  //    race another writer on the shared base key.
  let placed = false
  let placedRid = ''
  const baseState = readRecoveryEnvelopeState(grant.slot)
  if (!forceFresh && baseState.ok && baseState.raw === null) {
    const res = await writeRecoveryEnvelope(grant.slot, '', envelope, null, () => stillValid(epoch, seq))
    if (epoch !== webEpoch || seq !== webSealSeq) return
    if (res === 'ok') {
      placed = true
      placedRid = ''
    } else if (res === 'stale') {
      return
    } else if (res === 'unavailable') {
      webSealState.value = 'failed'
      return
    } else if (res === 'contended') {
      forceFresh = true
      // another page owns base creation -> fall through to a fresh record.
    }
    // 'conflict': base was taken meanwhile -> fall through to a fresh record.
  }
  if (!placed) {
    const fresh = newRecoveryRecordId()
    if (!fresh) {
      webSealState.value = 'failed'
      return
    }
    const res = await writeRecoveryEnvelope(grant.slot, fresh, envelope, null, () => stillValid(epoch, seq))
    if (epoch !== webEpoch || seq !== webSealSeq) return
    if (res !== 'ok') {
      if (res !== 'stale') webSealState.value = 'failed'
      return
    }
    placed = true
    placedRid = fresh
  }
  webSealedRecords.set(key, { rid: placedRid, draft, opNo, baseline, submitted: submitted !== null, raw: rawNext, slot: grant.slot })
  if (webContext.value === key) webEnvelopeRaw = rawNext
  webMarkProtected(key, grant.slot)
  webChooserDrafts.value = []
  webSaveAsNotice.value = ''
  webSealState.value = 'sealed'
}

/** Await any pending/late seal so tests and submit can rely on the settled state. */
async function webFlushSeal(): Promise<void> {
  if (webSealTimer !== null) {
    clearTimeout(webSealTimer)
    webSealTimer = null
    await sealWebDraftNow()
  }
}

async function submitWebPending(): Promise<void> {
  const grant = webRecovery.value
  if (!grant || webState.value !== 'ready' || !webIdentity.value) return
  if (webTemporaryMode.value) return
  if (!webEnsureGrant()) return
  // Single-send guard: a second click (or a concurrent call) while a submit
  // is validating/sealing/sending is refused.  The browser MAY still retry at
  // the transport level on a hard disconnect — the app never auto re-sends and
  // never claims a single transport; idempotency belongs to the synthetic service.
  if (webSubmitInFlight.value) return
  const draft = webDraft.value
  if (draft === '') return
  if (!validWebOpNo(webOpNoInput.value)) return
  const baseline = webBaselineInput.value
  if (!Number.isSafeInteger(baseline) || baseline < 1) return
  if (webSubmittedOp.value) return
  // A strictly matched receipt already resolved this exact draft + number:
  // never re-send it (the guard lifts as soon as the draft or number changes).
  if (webMatchedReceipt.value) return
  webSubmitInFlight.value = true
  try {
    const epoch = webEpoch
    // Freeze the submission: from here the draft and the number are immutable
    // and every seal of this domain carries submitted=true.
    const submission: WebOpSubmission = {
      op_no: webOpNoInput.value,
      baseline,
      content_fp: await sha256Hex(draft),
    }
    if (epoch !== webEpoch) return
    webSubmittedOp.value = submission
    // POST ONLY after the submitted=true sealed record (original number +
    // digest + baseline) has actually landed; a failed/conflicted seal means
    // NO send (the pending flag is rolled back to unsent).
    if (webSealTimer !== null) {
      clearTimeout(webSealTimer)
      webSealTimer = null
    }
    await sealWebDraftNow()
    if (epoch !== webEpoch) return
    if (webTemporaryMode.value) return
    if (!webGrantActive(grant)) {
      webSubmittedOp.value = null
      webShowUnverified('expired', 'WEB_RECOVERY_EXPIRED')
      return
    }
    // Vue refs wrap the stored object in a reactive proxy, so identity
    // comparison (===) is unreliable: verify by fields + epoch instead.
    const pending = webSubmittedOp.value
    const sealCarriesThisOp = pending !== null
      && pending.op_no === submission.op_no
      && pending.baseline === submission.baseline
      && pending.content_fp === submission.content_fp
    if (webSealState.value !== 'sealed' || !sealCarriesThisOp) {
      webSubmittedOp.value = null
      return
    }
    const identityKey = webContext.value
    // The unresolved submission is remembered per identity (memory only): a
    // peer change, identity switch or re-verify never loses the original number.
    webPendingOps.set(identityKey, submission)
    const result = await submitWebPendingOperation(grant, submission)
    if (epoch !== webEpoch || identityKey !== webContext.value) {
      // The domain moved (switch/hide/revoke) mid-transport: the sealed
      // envelope of the OLD slot still carries submitted=true, so returning to
      // that domain restores the pending op and queries by the original number.
      return
    }
    if (!webGrantActive(grant)) {
      // Authorization expired during the transport: lock, keep pending only as
      // memory (no display) — never claim anything after expiry.
      webShowUnverified('expired', 'WEB_RECOVERY_EXPIRED')
      return
    }
    if (result.kind === 'matched') {
      webSubmittedOp.value = null
      webPendingOps.delete(identityKey)
      webMatchedReceipt.value = true
      webReceipt.value = { status: 'matched', result_version: result.result_version }
      // The OPERATION result and the TEXT still being protected are two
      // different things: the draft is claimed as landed ONLY when a live read
      // shows OUR OWN record still holds its original bytes (never events alone).
      const ownState = webRecoveryError.value ? { kind: 'unreadable' as const, rec: undefined } : webOwnRecordState(grant.slot, identityKey)
      if (ownState.kind === 'own' && ownState.rec) {
        webSealedRecords.set(identityKey, {
          ...ownState.rec,
          draft,
          opNo: submission.op_no,
          baseline: submission.baseline,
          submitted: true,
        })
        webMarkProtected(identityKey, grant.slot)
        webSealState.value = 'sealed'
      } else {
        webSealedRecords.delete(identityKey)
        if (ownState.kind === 'gone') {
          // Our submitted record is gone: the text is unlanded (never pretend sealed).
          if (webContext.value === identityKey) webEnvelopeRaw = null
          webSealState.value = 'failed'
        } else if (ownState.kind === 'unreadable') {
          webSealState.value = 'failed'
        } else {
          // Another page changed our record: never adopt its bytes.
          if (webContext.value === identityKey) webEnvelopeRaw = null
          webSealState.value = 'conflict'
        }
      }
      return
    }
    if (result.kind === 'conflict') {
      // A definitive conflict keeps the input and the number for manual
      // resolution; it is NOT reported as synced and NOT auto re-sent.
      webSubmittedOp.value = null
      webPendingOps.delete(identityKey)
      webReceipt.value = { status: 'conflict' }
      await sealWebDraftNow()
      return
    }
    // unknown / invalid: keep the original number and the pending flag; NEVER
    // auto re-send, and never let new input overwrite the pending operation.
    webReceipt.value = { status: 'unknown' }
  } finally {
    webSubmitInFlight.value = false
  }
}

async function lookupWebLostAnswer(): Promise<void> {
  const grant = webRecovery.value
  const submitted = webSubmittedOp.value
  if (!grant || !submitted || webState.value !== 'ready') return
  if (webTemporaryMode.value) return
  if (!webEnsureGrant()) return
  // No manual lookup while a submit is validating/sealing/sending: concurrent
  // queries must never race the in-flight POST or overwrite its outcome.
  if (webSubmitInFlight.value) return
  webLookupInFlight.value = true
  try {
    const epoch = webEpoch
    const identityKey = webContext.value
    // Reopen lookup after a lost answer is a GET by the ORIGINAL number only.
    const result = await lookupWebPendingOperation(grant, submitted)
    // Out-of-order answers (a switch/hide/revoke in between, or a newer
    // pending op) are discarded — they never overwrite current state.
    if (epoch !== webEpoch || identityKey !== webContext.value) return
    if (webSubmittedOp.value !== submitted) return
    if (result.kind === 'matched') {
      webSubmittedOp.value = null
      webPendingOps.delete(identityKey)
      webMatchedReceipt.value = true
      webReceipt.value = { status: 'matched', result_version: result.result_version }
      // Same rule as the POST receipt: the confirmation is about the OP; the
      // TEXT is claimed as protected only when a live read shows OUR OWN
      // record still holds its original bytes (never events alone).
      const ownState = webRecoveryError.value ? { kind: 'unreadable' as const, rec: undefined } : webOwnRecordState(grant.slot, identityKey)
      if (ownState.kind === 'own' && ownState.rec) {
        webSealedRecords.set(identityKey, {
          ...ownState.rec,
          draft: webDraft.value,
          opNo: submitted.op_no,
          baseline: submitted.baseline,
          submitted: true,
        })
        webMarkProtected(identityKey, grant.slot)
      } else {
        webSealedRecords.delete(identityKey)
        if (ownState.kind === 'gone') {
          if (webContext.value === identityKey) webEnvelopeRaw = null
          if (webSealState.value === 'sealed') webSealState.value = 'failed'
        } else if (ownState.kind === 'changed') {
          if (webContext.value === identityKey) webEnvelopeRaw = null
          if (webSealState.value === 'sealed') webSealState.value = 'conflict'
        } else if (ownState.kind === 'unreadable') {
          if (webSealState.value === 'sealed') webSealState.value = 'failed'
        }
      }
      return
    }
    if (result.kind === 'conflict') {
      webReceipt.value = { status: 'conflict' }
      return
    }
    if (result.kind === 'not_found') {
      // A 404 alone cannot prove the POST never arrived (the transport may
      // have landed it after the connection broke): keep the ORIGINAL number
      // pending (原号待核), GET-only, never re-send.
      webReceipt.value = { status: 'not_found' }
      return
    }
    webReceipt.value = { status: 'unknown' }
  } finally {
    webLookupInFlight.value = false
  }
}

function restoreWebDraft(): void {
  const payload = webRestorePayload
  const rec = webRestoreRecord
  if (!payload || !rec || webState.value !== 'ready' || !webContext.value) return
  if (webTemporaryMode.value) return
  if (!webEnsureGrant()) return // the recovery authorization must not be expired
  const current = webDrafts.get(webContext.value) ?? ''
  if (current !== '') return // never overwrite a newer edit
  const key = webContext.value
  webDraft.value = payload.draft
  webDrafts.set(key, payload.draft)
  webOpNoInput.value = payload.op_no
  webBaselineInput.value = payload.baseline
  rememberWebDraftOp()
  webMarkProtected(key, rec.slot)
  webMatchedReceipt.value = false
  webRestoreOffered.value = false
  webRestorePayload = null
  webRestoreRecord = null
  webSealedRecords.set(key, { rid: rec.rid, draft: payload.draft, opNo: payload.op_no, baseline: payload.baseline, submitted: payload.submitted, raw: rec.raw, slot: rec.slot })
  if (webContext.value === key) webEnvelopeRaw = rec.raw
  webSealState.value = 'sealed'
  if (payload.submitted) {
    const pend = webAdoptPendingOp(key, payload)
    if (pend) {
      webOpNoInput.value = pend.op_no
      webBaselineInput.value = pend.baseline
      void lookupWebLostAnswer()
    }
  }
}

/** Explicit choice from the multi-draft list: keep this draft and continue
 *  (loads it into the editor and binds its record; every other record stays
 *  untouched in storage).  Never silently overwrites anything. */
function adoptWebChooserDraft(entry: WebChooserDraft): void {
  if (webState.value !== 'ready' || !webContext.value) return
  if (webTemporaryMode.value) return
  // Choosing a draft is a recovery action: the authorization must still be
  // valid and not expired (an expired grant locks and selects nothing).
  if (!webEnsureGrant()) return
  const grant = webRecovery.value
  if (!grant) return
  if (webSubmittedOp.value !== null || webSubmitInFlight.value || webDraft.value !== '') return
  const key = webContext.value
  const slot = grant.slot
  webDraft.value = entry.draft
  webDrafts.set(key, entry.draft)
  webOpNoInput.value = entry.opNo
  webBaselineInput.value = entry.baseline
  rememberWebDraftOp()
  webMarkProtected(key, slot)
  webSealedRecords.set(key, { rid: entry.rid, draft: entry.draft, opNo: entry.opNo, baseline: entry.baseline, submitted: entry.submitted, raw: entry.raw, slot })
  if (webContext.value === key) webEnvelopeRaw = entry.raw
  webSealState.value = 'sealed'
  webChooserDrafts.value = []
  webRestoreOffered.value = false
  webRestorePayload = null
  webRestoreRecord = null
  webMatchedReceipt.value = false
  webReceipt.value = null
  webSaveAsNotice.value = ''
  if (entry.submitted) {
    const p: WebRecoveryPayload = { draft: entry.draft, op_no: entry.opNo, baseline: entry.baseline, content_fp: entry.content_fp, submitted: true }
    const pend = webAdoptPendingOp(key, p)
    if (pend) {
      webOpNoInput.value = pend.op_no
      webBaselineInput.value = pend.baseline
      void lookupWebLostAnswer()
    }
  }
}

/** Explicit save-as from the multi-draft list: write a COPY of this draft as
 *  its OWN new independent record (fresh random rid, compare-null); the
 *  source record and every other record are never overwritten or deleted.
 *  Pending (submitted) drafts can NOT be saved-as (no save-as-then-resend). */
async function saveAsWebChooserDraft(entry: WebChooserDraft): Promise<void> {
  const grant = webRecovery.value
  const identity = webIdentity.value
  if (!grant || !identity || webState.value !== 'ready' || !webContext.value) return
  if (webTemporaryMode.value || !webGrantActive(grant)) return
  if (entry.submitted) return
  const epoch = webEpoch
  const payload: WebRecoveryPayload = { draft: entry.draft, op_no: entry.opNo, baseline: entry.baseline, content_fp: entry.content_fp, submitted: false }
  const envelope = await sealRecoveryPayload(grant, webOrigin(), identity, payload)
  if (epoch !== webEpoch || !envelope) return
  const rid = newRecoveryRecordId()
  if (!rid) {
    webSaveAsNotice.value = '另存失败：原记录保持不变'
    return
  }
  const res = await writeRecoveryEnvelope(grant.slot, rid, envelope, null, () => (
    epoch === webEpoch && webState.value === 'ready' && !webTemporaryMode.value && webRecovery.value?.slot === grant.slot && Date.now() < grant.expiresAt
  ))
  if (epoch !== webEpoch) return
  webSaveAsNotice.value = res === 'ok'
    ? '已另存为独立草稿（本设备）；原记录未被覆盖'
    : '另存失败：原记录保持不变'
}

/**
 * Session ready with a valid grant: decrypt ALL stored records for OUR slot.
 *  - storage read failure → fixed notice, nothing overwritten;
 *  - any record that cannot be verified (wrong key / tamper / corrupt / origin
 *    or domain mismatch) is KEPT untouched and never displayed;
 *  - normal key rotation (old_key_b64): each old-key record is re-encrypted to
 *    the CURRENT key under the slot lock, verifying the new ciphertext INSIDE
 *    the lock before the compare-set replace; a failure keeps the original;
 *  - one record → cold restore and bind it; TWO OR MORE records → never pick
 *    one silently: the teacher chooses (keep/continue or save-as);
 *  - every await re-checks epoch, temporary mode and the absolute expiry.
 */
async function webRecoveryOnReady(grant: WebRecoveryGrant, identity: WebIdentity): Promise<void> {
  const epoch = webEpoch
  const key = webCanonicalKey(identity)
  if (webTemporaryMode.value) return
  if (!webGrantActive(grant)) {
    webShowUnverified('expired', 'WEB_RECOVERY_EXPIRED')
    return
  }
  // Protected in-memory input is bound to the slot it was protected under: a
  // grant for ANOTHER slot (even a valid one with its own records) must not
  // reveal the old draft/op/baseline nor drop/overwrite any ciphertext.  Keep
  // everything hidden and intact until the original slot verifies again.
  if (webProtectedKeys.has(key)) {
    const boundSlot = webKeySlots.get(key) ?? webSealedRecords.get(key)?.slot ?? ''
    if (boundSlot !== grant.slot) {
      webRecoveryError.value = true
      webSealState.value = 'failed'
      webEnvelopeRaw = null
      return
    }
  }
  const list = listRecoveryRecordRaws(grant.slot)
  if (!list.ok) {
    webRecoveryError.value = true
    webSealState.value = 'failed'
    webEnvelopeRaw = null
    return
  }
  webSealState.value = list.entries.length === 0 ? 'idle' : 'restoring'
  type OpenedRecord = { rid: string; raw: string; payload: WebRecoveryPayload; usedOld: boolean }
  const opened: OpenedRecord[] = []
  let undecryptable = 0
  for (const ent of list.entries) {
    let env: unknown = null
    try {
      env = JSON.parse(ent.raw)
    } catch {
      env = null
    }
    const res = await openRecoveryEnvelope(grant, webOrigin(), identity, env)
    if (epoch !== webEpoch || webTemporaryMode.value || !webGrantActive(grant)) return
    if (res) opened.push({ rid: ent.rid, raw: ent.raw, payload: res.payload, usedOld: res.usedOldKey })
    else undecryptable += 1
  }
  // Normal key rotation: re-encrypt old-key records to the CURRENT key, each
  // inside the slot lock: stillValid → verify(new) → full-raw compare → set.
  webRotationNote.value = false
  if (opened.some((o) => o.usedOld)) {
    for (const o of opened) {
      if (!o.usedOld) continue
      const newEnvelope = await sealRecoveryPayload(grant, webOrigin(), identity, o.payload)
      if (epoch !== webEpoch || webTemporaryMode.value || !webGrantActive(grant)) return
      if (!newEnvelope) {
        webRotationNote.value = true
        continue
      }
      const res = await writeRecoveryEnvelope(
        grant.slot,
        o.rid,
        newEnvelope,
        o.raw,
        () => epoch === webEpoch && webState.value === 'ready' && !webTemporaryMode.value && webRecovery.value?.slot === grant.slot && Date.now() < grant.expiresAt,
        async () => (await verifyRecoveryEnvelope(grant, webOrigin(), identity, newEnvelope)) !== null,
      )
      if (epoch !== webEpoch || webTemporaryMode.value || !webGrantActive(grant)) return
      if (res === 'ok') {
        o.raw = JSON.stringify(newEnvelope)
        o.usedOld = false
      } else if (res === 'stale') {
        return
      } else {
        webRotationNote.value = true
      }
    }
  }
  webRecoveryError.value = false
  webUnreadableRecords.value = undecryptable > 0
  if (opened.length === 0) {
    if (undecryptable > 0) {
      // Nothing verifiable: keep every record, show nothing, never overwrite.
      webRecoveryError.value = true
      webSealState.value = 'failed'
      webEnvelopeRaw = null
      return
    }
    webEnvelopeRaw = null
    // A protected identity's input may be shown again only under the SAME
    // slot it was protected for: a grant for another slot reveals nothing.
    const slotOk = !webProtectedKeys.has(key)
      || webKeySlots.get(key) === grant.slot
      || webSealedRecords.get(key)?.slot === grant.slot
    if (!slotOk) {
      webSealState.value = 'failed'
      return
    }
    webSealState.value = 'idle'
    const m0 = webDrafts.get(key) ?? ''
    if (m0 !== '') webDraft.value = m0
    const op0 = webDraftOps.get(key)
    if (op0) {
      webOpNoInput.value = op0.opNo
      webBaselineInput.value = op0.baseline
    }
    // Once shown under a verified grant, this input is protected from then on
    // (pure-memory drafts that never saw the capability stay unprotected).
    if (webProtectedKeys.has(key) || m0 !== '' || op0 !== undefined) webMarkProtected(key, grant.slot)
    const pend = webAdoptPendingOp(key, null)
    if (pend) {
      webOpNoInput.value = pend.op_no
      webBaselineInput.value = pend.baseline
    }
    return
  }
  const memory = webDrafts.get(key) ?? ''
  const rec = webSealedRecords.get(key)
  const ownMatch = rec
    ? opened.find((o) => (
        o.rid === rec.rid
        && o.payload.draft === rec.draft
        && o.payload.op_no === rec.opNo
        && o.payload.baseline === rec.baseline
        && o.payload.submitted === rec.submitted
      ))
    : undefined
  if (rec && !ownMatch) {
    // Our previously owned record was rewritten or removed by another page
    // while we were away: never claim its bytes and never overwrite it.
    webSealedRecords.delete(key)
    if (webContext.value === key) webEnvelopeRaw = null
  }
  if (ownMatch) {
    const p = ownMatch.payload
    webSealedRecords.set(key, { rid: ownMatch.rid, draft: p.draft, opNo: p.op_no, baseline: p.baseline, submitted: p.submitted, raw: ownMatch.raw, slot: grant.slot })
    if (webContext.value === key) webEnvelopeRaw = ownMatch.raw
    webMarkProtected(key, grant.slot)
    webSealState.value = 'sealed'
    webChooserDrafts.value = []
    if (memory === '') {
      webDraft.value = p.draft
      webDrafts.set(key, p.draft)
      webOpNoInput.value = p.op_no
      webBaselineInput.value = p.baseline
      const pend = webAdoptPendingOp(key, p)
      if (pend) {
        webOpNoInput.value = pend.op_no
        webBaselineInput.value = pend.baseline
        await lookupWebLostAnswer()
      }
      return
    }
    if (memory === p.draft) {
      // Verified: the protected memory draft equals the decrypted record, so it
      // is shown again (inputs were cleared by apply for protected keys).
      webDraft.value = memory
      // Returning to the same domain shows its own original pending number and
      // baseline: manual unsealed memory (this identity only) wins over the
      // sealed record; otherwise the sealed record's values are shown.
      const memOp = webDraftOps.get(key)
      webOpNoInput.value = memOp ? memOp.opNo : p.op_no
      webBaselineInput.value = memOp ? memOp.baseline : p.baseline
      const pend = webAdoptPendingOp(key, p)
      if (pend) {
        webOpNoInput.value = pend.op_no
        webBaselineInput.value = pend.baseline
        await lookupWebLostAnswer()
        return
      }
      if (memOp && (memOp.opNo !== p.op_no || memOp.baseline !== p.baseline)) {
        // A manual op-number/baseline edit that never landed: re-seal it onto
        // OUR OWN record (the lock compare still blocks stale overwrites).
        webSealState.value = 'sealing'
        scheduleWebAutoSeal()
      }
      return
    }
    // Newer in-memory edit on top of OUR OWN sealed base: keep it, offer
    // restore, re-seal onto our own record.
    webDraft.value = memory
    webRestorePayload = p
    webRestoreRecord = { rid: ownMatch.rid, raw: ownMatch.raw, slot: grant.slot }
    webRestoreOffered.value = true
    const memOp = webDraftOps.get(key)
    const own = memOp ?? { opNo: p.op_no, baseline: p.baseline }
    webOpNoInput.value = own.opNo
    webBaselineInput.value = own.baseline
    const pend = webAdoptPendingOp(key, null)
    if (pend) {
      webOpNoInput.value = pend.op_no
      webBaselineInput.value = pend.baseline
      await lookupWebLostAnswer()
      return
    }
    webSealState.value = 'sealing'
    scheduleWebAutoSeal()
    return
  }
  if (memory === '') {
    if (opened.length === 1) {
      // Cold open with a single stored draft: restore it and bind its record.
      const o = opened[0]
      const p = o.payload
      webDraft.value = p.draft
      webDrafts.set(key, p.draft)
      webOpNoInput.value = p.op_no
      webBaselineInput.value = p.baseline
      webSealedRecords.set(key, { rid: o.rid, draft: p.draft, opNo: p.op_no, baseline: p.baseline, submitted: p.submitted, raw: o.raw, slot: grant.slot })
      if (webContext.value === key) webEnvelopeRaw = o.raw
      webMarkProtected(key, grant.slot)
      webSealState.value = 'sealed'
      webChooserDrafts.value = []
      const pend = webAdoptPendingOp(key, p)
      if (pend) {
        webOpNoInput.value = pend.op_no
        webBaselineInput.value = pend.baseline
        await lookupWebLostAnswer()
      }
      return
    }
    // TWO (or more) independently staged drafts: never pick one silently.
    // The teacher chooses which to keep (adopt) or save-as; nothing is deleted
    // or overwritten.
    webChooserDrafts.value = opened.map((o) => ({
      rid: o.rid,
      raw: o.raw,
      draft: o.payload.draft,
      opNo: o.payload.op_no,
      baseline: o.payload.baseline,
      submitted: o.payload.submitted,
      content_fp: o.payload.content_fp,
    }))
    webSealState.value = 'idle'
    if (webContext.value === key) webEnvelopeRaw = null
    const pend = webAdoptPendingOp(key, null)
    if (pend) {
      webOpNoInput.value = pend.op_no
      webBaselineInput.value = pend.baseline
      await lookupWebLostAnswer()
    }
    return
  }
  // memory !== '' and no own record matched: the verified grant lets us show
  // the in-memory draft again, but it is NOT landed — keep it displayed and
  // guarded; the next seal writes a fresh independent record (never
  // overwrites another record).
  if (webContext.value === key) webEnvelopeRaw = null
  if (memory !== '') webDraft.value = memory
  webMarkProtected(key, grant.slot)
  const memOp2 = webDraftOps.get(key)
  if (opened.length === 1) {
    webRestorePayload = opened[0].payload
    webRestoreRecord = { rid: opened[0].rid, raw: opened[0].raw, slot: grant.slot }
    webRestoreOffered.value = true
  }
  const own = memOp2 ?? (rec ? { opNo: rec.opNo, baseline: rec.baseline } : null)
  if (own) {
    webOpNoInput.value = own.opNo
    webBaselineInput.value = own.baseline
  }
  webSealState.value = 'conflict'
  const pend = webAdoptPendingOp(key, null)
  if (pend) {
    webOpNoInput.value = pend.op_no
    webBaselineInput.value = pend.baseline
    await lookupWebLostAnswer()
    return
  }
}

async function webBootstrap(): Promise<void> {
  if (!webOriginTrusted()) {
    webShowUnverified('rejected', 'WEB_ORIGIN_UNTRUSTED')
    return
  }
  const result = await readWebSession()
  if (webPageHidden) return
  if (result.garden !== undefined) return garden.enter(result.garden)
  applyWebSession(result)
}

async function recheckWebSession(): Promise<void> {
  // EVERY recheck goes through the same origin gate as boot: an untrusted
  // origin never even issues the boundary request.
  if (!webOriginTrusted()) {
    webShowUnverified('rejected', 'WEB_ORIGIN_UNTRUSTED')
    return
  }
  // While the recheck is unconfirmed, the old identity and draft are hidden at
  // once; they reappear only when the same trusted identity verifies again.
  webShowUnverified('connecting', '')
  const result = await readWebSession()
  if (webPageHidden || result.status === 'stale') return
  if (result.garden !== undefined || gardenUi.value.enabled) return garden.enter(result.garden ?? null)
  applyWebSession(result)
}

// --- P2a round 2: unconfirmed-input leave protection (web runtime only) -----

/** Live read: does OUR OWN record still hold the exact RAW envelope bytes we
 *  recorded (same ri d)?  Never rely on storage events alone: a live read is
 *  authoritative.  Returns the record classification for the active owner. */
function webOwnRecordState(slot: string, key: string): { kind: 'own' | 'changed' | 'gone' | 'unreadable'; rec: WebSealedRecord | undefined } {
  const rec = webSealedRecords.get(key)
  if (!rec || rec.slot !== slot) return { kind: 'gone', rec: undefined }
  const st = readRecoveryRecordState(slot, rec.rid)
  if (!st.ok) return { kind: 'unreadable', rec }
  if (st.raw === null) return { kind: 'gone', rec }
  if (st.raw !== rec.raw) return { kind: 'changed', rec }
  return { kind: 'own', rec }
}

/** Adopt an unresolved submitted operation for this identity: our in-memory
 *  pending record always wins; otherwise (only when allowed) the sealed
 *  submitted payload.  It stays visible and is queried GET-only, never re-sent. */
function webAdoptPendingOp(key: string, payload: WebRecoveryPayload | null): WebOpSubmission | null {
  const existing = webPendingOps.get(key)
  if (existing) {
    webSubmittedOp.value = existing
    return existing
  }
  if (payload && payload.submitted && payload.op_no !== '') {
    const p: WebOpSubmission = { op_no: payload.op_no, baseline: payload.baseline, content_fp: payload.content_fp }
    webPendingOps.set(key, p)
    webSubmittedOp.value = p
    return p
  }
  return null
}

/**
 * True only when THIS identity's draft is still protected by OUR OWN sealed
 * record: the same draft, the current manual op-number/baseline still equal
 * to what was sealed (a number/baseline-only edit that never landed also
 * blocks leaving), and — checked by a LIVE read of OUR OWN record (active and
 * background domains alike) — it still holds the exact raw bytes we recorded.
 * Temporary mode never reads storage: any draft there is unconfirmed.
 */
function webDraftCovered(key: string, draft: string): boolean {
  if (webTemporaryMode.value) return false
  const rec = webSealedRecords.get(key)
  if (!rec || rec.draft !== draft) return false
  if (key === webContext.value && webState.value === 'ready') {
    const opNo = validWebOpNo(webOpNoInput.value) ? webOpNoInput.value : ''
    const baseline = Number.isSafeInteger(webBaselineInput.value) && webBaselineInput.value >= 1 ? webBaselineInput.value : 1
    if (opNo !== rec.opNo || baseline !== rec.baseline) return false
  } else {
    const memOp = webDraftOps.get(key)
    if (memOp && (memOp.opNo !== rec.opNo || memOp.baseline !== rec.baseline)) return false
  }
  const st = readRecoveryRecordState(rec.slot, rec.rid)
  return st.ok && st.raw !== null && st.raw === rec.raw
}

/**
 * True while unconfirmed web input exists: a submitted-but-unknown pending
 * operation, or any identity's draft not covered by its own live sealed
 * record (capability off ⇒ no records ⇒ round-2 semantics: any draft blocks;
 * temporary mode: any draft blocks).  Never reads storage for capability-off
 * or temporary pages (zero-storage invariant).
 */
function webHasUnconfirmedInput(): boolean {
  if (!webRuntime) return false
  if (webSubmitInFlight.value) return true
  if (webSubmittedOp.value) return true
  if (webTemporaryMode.value) {
    // Temporary mode: drafts of EVERY identity (including switched-away
    // ones) are unconfirmed page-memory input, and the leave guard must never
    // read storage here (zero-storage invariant).
    for (const draft of webTempDrafts.values()) {
      if (draft !== '') return true
    }
    return webDraft.value !== ''
  }
  for (const [key, draft] of webDrafts) {
    if (!webDraftCovered(key, draft)) return true
  }
  return false
}

/**
 * Another same-origin tab wrote or cleared storage (storage event).  The event
 * is only a trigger; nothing here mutates the expected raw of an in-flight
 * seal (stillValid + the captured expectedRaw decide at the lock), and other
 * pages' records are never touched.  Only OUR OWN record's live bytes matter:
 *  - unchanged                    → nothing to do;
 *  - changed / removed by a peer  → coverage is lost at once (leave guard
 *    arms; state conflict/failed); never adopt the foreign bytes; the next
 *    save lands as a fresh INDEPENDENT record instead of overwriting;
 *  - read failure                 → fail closed (error notice, guard armed).
 * Temporary mode never reads storage.
 */
function onWebStorageChanged(event: StorageEvent): void {
  if (!webRuntime || webTemporaryMode.value) return
  const grant = webRecovery.value
  if (!grant || webState.value !== 'ready' || !webIdentity.value) return
  if (webRecoveryError.value) return
  const base = recoveryEnvelopeKey(grant.slot)
  // key === null is localStorage.clear(): our records may have been wiped too.
  if (event.key !== null && event.key !== base && !event.key.startsWith(base + '.')) return
  if (!webGrantActive(grant)) {
    webShowUnverified('expired', 'WEB_RECOVERY_EXPIRED')
    return
  }
  const key = webContext.value
  const state = webOwnRecordState(grant.slot, key)
  if (state.kind === 'unreadable') {
    webRecoveryError.value = true
    webSealState.value = 'failed'
    webSealedRecords.delete(key)
    if (webContext.value === key) webEnvelopeRaw = null
    return
  }
  if (state.kind === 'own') return
  if (state.kind === 'gone' || state.kind === 'changed') {
    webSealedRecords.delete(key)
    if (webContext.value === key) webEnvelopeRaw = null
    if (webSealState.value === 'sealed') webSealState.value = state.kind === 'gone' ? 'failed' : 'conflict'
  }
}

/**
 * Intercept accidental close/reload/navigation ONLY while unconfirmed input
 * exists.  Clearing the drafts or unmounting disarms it.  The draft text is
 * never rendered, logged or transmitted here; no storage is written.
 */
function onWebBeforeUnload(event: BeforeUnloadEvent): void {
  if (!webRuntime || !(gardenUi.value.enabled ? gardenUi.value.risk || garden.daily.risk() : webHasUnconfirmedInput())) return
  event.preventDefault()
  event.returnValue = ''
}

/**
 * Leaving the page (or entering the browser back/forward cache) hides the
 * verified identity and the draft text at once; nothing may be shown again
 * until a fresh same-origin verification after a persisted restore.
 */
function onWebPageHide(): void {
  if (!webRuntime) return
  webPageHidden = true
  garden.dispose()
  webShowUnverified('connecting', '')
}

/**
 * Back/forward-cache restore: the page returns with its old in-memory state,
 * so it MUST re-verify the same-origin boundary before showing identity or
 * input again.  Answers from before the hide stay stale (ticket) or are
 * ignored while hidden (webPageHidden).
 */
function onWebPageShow(event: PageTransitionEvent): void {
  if (!webRuntime) return
  if (!event || event.persisted !== true) return
  webPageHidden = false
  void recheckWebSession()
}

async function bootstrap(): Promise<void> {
  if (webRuntime) {
    // Browser entry: synthetic same-origin boundary only. No close handlers,
    // no pywebview wait, no local API, no local token.
    await webBootstrap()
    return
  }
  // Desktop entry is loopback-only: refuse a non-loopback page before any
  // host handshake (Node harnesses without window.location skip this).
  const loc = (window as unknown as {
    location?: { hostname?: string; protocol?: string }
  }).location
  if (loc && typeof loc.hostname === 'string' && loc.hostname.length > 0) {
    const loopback =
      loc.hostname === '127.0.0.1' ||
      loc.hostname === '::1' ||
      loc.hostname === '[::1]' ||
      loc.hostname === 'localhost'
    if (!loopback || (typeof loc.protocol === 'string' && loc.protocol !== 'http:')) {
      bootState.value = 'error'
      bootError.value = '本机桌面入口仅限回环地址：请从桌面应用打开。'
      return
    }
  }
  registerPageHandlers({
    onRequestClose: (id, generation) => {
      void onRequestClose(id, generation)
    },
    onCloseAborted: (id, reason) => onCloseAborted(id, reason),
  })
  // pywebview injects ``window.pywebview`` (and fills ``api``) after the
  // page starts: never treat "not injected yet" as a fatal error — wait for
  // the actual function we need before deciding the host is missing.
  let bootstrapNotice = ''
  const ready = await waitForApi(() => isBootstrapApiReady(runtimeHost()))
  const host = runtimeHost()
  if (!ready || !host?.api?.get_bootstrap) {
    bootState.value = 'error'
    bootError.value = '未检测到桌面宿主：请在本地桌面应用中打开本页面。'
    return
  }
  pageHost.value = host.api
  try {
    const bootstrapInfo = await host.api.get_bootstrap!()
    if (bootstrapInfo?.bridge_protocol !== BRIDGE_PROTOCOL) {
      bootState.value = 'error'
      bootError.value = '页面与宿主协议版本不一致：请联系维护者更新应用。'
      return
    }
    if (typeof bootstrapInfo.launch_token !== 'string' || bootstrapInfo.launch_token.length === 0) {
      bootState.value = 'error'
      bootError.value = '本机启动令牌缺失：请从桌面应用重新启动。'
      return
    }
    setSessionToken(bootstrapInfo.launch_token)
    // The query only requests the panel. The local factory must separately
    // install the protected API; the server authenticates every binding.
    copySite.value = typeof bootstrapInfo.copy_site === 'string' ? bootstrapInfo.copy_site : null
    copyEnabled.value = copySite.value !== null ||
      window.location?.search?.split(/[?&]/).includes('p26=1') === true
    if (copySite.value !== null) {
      window.addEventListener?.('online', pollCopy)
      window.addEventListener?.('focus', checkCopyTime)
      window.addEventListener?.('pageshow', checkCopyTime)
    }
    applyAllowedModules(bootstrapInfo.allowed_modules)
    try {
      const ui = await host.api.get_ui_state?.()
      setupGuideSeen.value = ui?.setup_guide_seen === true
      setupServicesSeen.value = ui?.setup_services_seen === true
    } catch {
      setupGuideSeen.value = false
      setupServicesSeen.value = false
    } finally {
      setupGuideReady.value = true
    }
    pageTicket =
      typeof bootstrapInfo.page_ticket === 'string'
        ? bootstrapInfo.page_ticket
        : ''
    bootstrapNotice =
      typeof bootstrapInfo.maintenance_notice === 'string'
        ? bootstrapInfo.maintenance_notice
        : ''
    const readyResult = await host.api.page_ready?.({
      bridge_protocol: BRIDGE_PROTOCOL,
      page_ticket: pageTicket || undefined,
      update_install: bootstrapInfo.update_install ?? null,
    })
    if (readyResult && readyResult.accepted === false) {
      bootState.value = 'error'
      bootError.value = readyResult.update_install_error
        ? `更新就绪确认失败：${readyResult.update_install_error}`
        : '宿主未接受页面握手：请联系维护者更新应用。'
      return
    }
    // Re-send the page's current write barrier after the handshake; any
    // pre-ready notification was refused by the host.
    void syncPageBusy()
  } catch (err) {
    bootState.value = 'error'
    bootError.value = `初始化失败：${String(err)}`
    return
  }
  try {
    await reloadContext()
    // The new host only exposes a display-safe completion/protection notice;
    // show it after the restored business loaded, before the old window is
    // allowed to be destroyed by page_business_ready.
    maintenanceNotice.value = bootstrapNotice
    // page_ready runs before reloadContext: only now has this page loaded the
    // restored profile/business.  The host waits for this ack before it
    // destroys the old window during a restore.  Wait for the host-verified
    // ack before reading update state so a completion proof is only trusted
    // for this live ready page; a rejected/failed ack keeps the bounded
    // unresolved state readable but blocked.
    try {
      await host.api.page_business_ready?.({
        page_ticket: pageTicket || undefined,
      })
    } catch {
      // Keep the blocked recovery state; startup read below surfaces it.
    }
    // Read the local authoritative status (including any failed-install
    // digest) first, then start non-blocking network discovery. Neither a
    // normal failed check object nor a delayed/failed discovery may hide the
    // local digest or prevent the workbench from opening.
    void startupUpdateRecovery()
  } catch (err) {
    bootState.value = 'error'
    if (err instanceof ApiError) {
      bootError.value = `无法读取本地档案：${err.message}`
    } else {
      bootError.value = `无法读取本地档案：${String(err)}`
    }
  }
}

onBeforeUnmount(() => {
  registration.clear()
  if (copySite.value !== null) {
    window.removeEventListener?.('online', pollCopy)
    window.removeEventListener?.('focus', checkCopyTime)
    window.removeEventListener?.('pageshow', checkCopyTime)
  }
  lockCopy('')
  if (webRuntime) {
    garden.dispose()
    // Web runtime: unmount removes the leave/bfcache listeners (the guard is
    // gone) and releases nothing desktop-side was ever started.
    if (webSealTimer !== null) {
      clearTimeout(webSealTimer)
      webSealTimer = null
    }
    clearWebExpiryTimer()
    if (typeof window !== 'undefined' && typeof window.removeEventListener === 'function') {
      window.removeEventListener('beforeunload', onWebBeforeUnload)
      window.removeEventListener('pagehide', onWebPageHide)
      window.removeEventListener('pageshow', onWebPageShow)
      window.removeEventListener('storage', onWebStorageChanged)
    }
    return
  }
  if (typeof window !== 'undefined' && typeof window.removeEventListener === 'function') {
    window.removeEventListener('keydown', onShortcutKeydown, true)
  }
  autoSaveRunner?.stop()
  autoSaveRunner = null
  todoSyncRunner?.stop()
  todoSyncRunner = null
  updateSeq += 1
  clearUpdatePoll()
  pageBusyAlive = false
  themeController.dispose()
  if (pageBusyRetry !== null) {
    clearTimeout(pageBusyRetry)
    pageBusyRetry = null
  }
  // Best-effort final release; the host also resets on a new page_ready.
  if (pageTicket) {
    void runtimeHost()?.api?.set_page_busy?.({
      busy: false,
      seq: ++pageBusySeq,
      page_ticket: pageTicket,
    })
  }
})

onMounted(() => {
  if (webRuntime) {
    // Browser runtime: no desktop hooks at all — no shortcut keydown
    // listener, no auto-save runner, no Nextcloud runner and no __d1App /
    // close-choice selftest hooks (which expose update/shortcut internals).
    // Only the synthetic boundary session read runs, plus the web-only leave
    // protection (beforeunload) and the back/forward-cache guard
    // (pagehide hides, persisted pageshow re-verifies the same-origin boundary).
    if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
      window.addEventListener('beforeunload', onWebBeforeUnload)
      window.addEventListener('pagehide', onWebPageHide)
      window.addEventListener('pageshow', onWebPageShow)
      window.addEventListener('storage', onWebStorageChanged)
    }
    void bootstrap()
    return
  }
  if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    window.addEventListener('keydown', onShortcutKeydown, true)
  }
  // The real WebView has a document/body; Node component harnesses may not.
  // Do not keep test processes alive with background timers in that case.
  if (typeof document !== 'undefined' && document.body) {
    autoSaveRunner = createEditorAutoSave({
      bridge: () => editorBridge,
      intervalMinutes: () => desktopPreferences.state.autoSaveMinutes,
      blocked: () =>
        closeLocked.value
        || pageBusy.value
        || maintenanceLocked.value
        || currentBlockingDraft() !== null,
    })
    autoSaveRunner.start()
    void startNextcloudRunnerIfInstalled()
  }
  // Verification hooks for the packaged selftest driver: state and view
  // introspection only (no bypass of any validation or save path).
  ;(window as unknown as { __d1App?: object }).__d1App = {
    ready: () => bootState.value !== 'connecting',
    state: () => bootState.value,
    error: () => bootError.value,
    view: () => view.value.name,
    busy: () => pageBusy.value,
    // Close-protocol introspection for the real-window verification phases
    // (R1 §15.3 / R17): observable page-side facts, no state mutation.
    closeState: () => ({
      open: [...openCloseIds],
      verifying: [...verifyingCloseIds],
      aborted: [...abortedCloseIds],
      acceptedGeneration: acceptedCloseGeneration.value,
      locked: closeLocked.value,
      finalAllowed: closeFinalAllowed.value,
      activeId: activeCloseId.value,
      settingsDraft: isSettingsDraftBlocking(),
      taskChoiceVisible: closeChoiceVisible.value,
      taskChoiceId: closeChoice.value?.requestId ?? null,
      taskChoiceGeneration: closeChoice.value?.generation ?? null,
    }),
    updateState: () => updateStatus.value,
    updateOpen: () => updateOpen.value,
    updatePollActive: () => updatePollTimer !== null,
    closeUpdate: () => {
      updateOpen.value = false
    },
    refreshUpdate: () => refreshUpdateStatus(),
    openUpdate: () => openUpdateManual(),
    checkUpdate: () => checkForUpdate(true),
    checkUpdateInline: () => checkForUpdate(true, false),
    downloadUpdate: () => downloadUpdate(),
    cancelUpdate: () => cancelUpdate(),
    installUpdate: () => installUpdate(),
    switchUpdateChannel: (channel: UpdateChannel) => switchUpdateChannel(channel),
    updateSwitching: () => updateSwitching.value,
    installRequested: () => installRequested.value,
    installError: () => installError.value,
  }
  ;(window as unknown as { __d1AppCloseChoice?: object }).__d1AppCloseChoice = {
    visible: () => closeChoiceVisible.value,
    resolve: (choice: 'keep_waiting' | 'stop_and_exit') => resolveCloseTaskChoice(choice),
  }
  void bootstrap()
})
</script>

<template>
  <div v-if="webRuntime !== true" class="d1-page">
    <details v-if="copyEnabled === true" data-d1="protected-copy" open>
      <summary>{{ copySite === null ? '园所在线副本 · 手动上传' : '使用方式与个人档案保存' }}</summary>
      <button v-if="preparing" data-d1="offline-pause" @click="preparing = false">完成当前项目后暂停</button>
      <fieldset :disabled="copyBusy || closeLocked || closeFinalAllowed">
        <p role="status">{{ copyNotice }}</p>
        <button v-if="copyRescue" @click="retryRescue?.()">重试保护原输入</button>
        <template v-if="copySite !== null && !copyRescue">
          <fieldset v-if="!copySession" data-d1="copy-start">
            <legend>使用方式</legend>
            <label><input v-model="copyOnline" type="radio" :value="true" data-d1="copy-online" />在线服务</label>
            <label><input v-model="copyOnline" type="radio" :value="false" data-d1="copy-offline"
              @change="copyPassword = ''; registration.clear()" />纯本机使用</label>
          </fieldset>
          <p v-if="!copyOnline">纯本机：继续使用下方本机档案，不建立个人上传任务。</p>
          <template v-else>
            <p>园所地址：{{ copySite || '尚未配置，请先使用下方本机档案' }}</p>
            <p v-if="copySession" data-d1="copy-summary">
              {{ copySession.identity.site }} · {{ copySession.identity.kindergarten }} ·
              {{ copySession.identity.class_id }} · {{ copySession.identity.device }} ·
              {{ copySession.offline ? '离线，已转本地' : '已联网核验' }} ·
              {{ copySession.mode === 'auto' ? '服务器保存，自动上传' :
                 copySession.mode === 'manual' ? '服务器保存，手动上传' :
                 copySession.mode === 'local' ? '仅本机' : '未选择，不上传' }}
              · 未传 {{ copySession.pending }} 份
              <br />最近核验 {{ new Date(copySession.verified_at!).toLocaleString() }}
              · 下次核验 {{ new Date(due(copySession)).toLocaleString() }}
              · 到期 {{ new Date(copySession.expires_at).toLocaleString() }}
              · 最近接收 {{ copySession.received_at ? new Date(copySession.received_at).toLocaleString() : '尚未接收' }}
            </p>
            <fieldset :disabled="copyDirty || !!reviewMode || copyEnding" data-d1="copy-choice">
              <legend>这台电脑的个人档案</legend>
              <label><input type="radio" v-model="storeServer" :value="true" data-d1="copy-server" />存储在园所服务器</label>
              <label><input type="radio" v-model="storeServer" :value="false" data-d1="copy-local"
                @change="uploadChoice = ''" />仅保存在本机</label>
              <div>是否自动上传这台电脑上的修改？</div>
              <label><input type="radio" v-model="uploadChoice" value="auto" :disabled="!storeServer"
                data-d1="copy-auto" />联网后自动上传</label>
              <label><input type="radio" v-model="uploadChoice" value="manual" :disabled="!storeServer"
                data-d1="copy-manual" />由我手动上传</label>
              <button data-d1="copy-preview" :disabled="!copySession || (storeServer && !uploadChoice) ||
                copySession.mode === (storeServer ? uploadChoice : 'local')" @click="previewChoice">核对选择</button>
            </fieldset>
            <p v-if="changingMode && copySession && !reviewMode">
              新选择尚未生效，已暂停自动上传。
              <button @click="restoreChoice(copySession.mode)">取消变更</button>
            </p>
            <p>不会导入现有本机档案。仅本机时请使用下方本机工作台。个人上传设置不改变其他服务的传输。</p>
            <div v-if="reviewMode && copySession" data-d1="copy-review">
              {{ copySession.identity.kindergarten }} / {{ copySession.identity.teacher }} /
              {{ copySession.identity.profile_id }} · {{ modeLabel[reviewMode] }}。
              当前未传 {{ copySession.pending }} 份，{{ copyBusy ? '正在执行，请等待' : '当前无执行中操作' }}。
              <p v-if="reviewMode === 'auto'">确认后将上传积累的待传修改。未知先查原号，冲突和失败保留待处理。</p>
              <p v-else-if="reviewMode === 'local'">停止上传，原副本及未传修改隔离保留，原服务器版本不删除。</p>
              <p v-else>继续接收无冲突更新，仅点击立即上传才提交修改。</p>
              <button data-d1="copy-confirm" @click="copyAction('choose')">确认保存设置</button>
              <button data-d1="copy-cancel" @click="restoreChoice(copySession.mode)">取消</button>
            </div>
          </template>
        </template>
        <template v-if="!copySession && !copyRescue && copyOnline && copySite !== ''">
          <details v-if="copySite !== null" data-d1="copy-registration">
            <summary>注册、审核状态与本人选班</summary>
            <fieldset :disabled="enroll.busy">
              <label>园所<select v-model="enroll.site"><option value="S1">甲园</option><option value="S2">乙园</option></select></label>
              <label>登录名<input v-model="enroll.account" autocomplete="off" /></label>
              <label>显示姓名<input v-model="enroll.display_name" autocomplete="off" /></label>
              <label>密码<input v-model="enroll.password" type="password" autocomplete="off" /></label>
              <button @click="registration.submit('register')">申请注册</button>
              <button @click="registration.submit('status')">查询审核状态</button>
              <template v-if="enroll.choices.length && enroll.owner === enroll.account">
                <select v-model="enroll.class_id" aria-label="本人选择班级">
                  <option disabled value="">请选择班级</option>
                  <option v-for="c in enroll.choices" :key="c.class_id" :value="c.class_id">{{ c.name }}</option>
                </select>
                <button :disabled="!enroll.class_id" @click="registration.submit('class')">确认本人选班</button>
              </template>
              <p role="status">{{ enroll.notice }}</p>
            </fieldset>
          </details>
          <label>教师<input v-model="copyTeacher" autocomplete="off" /></label>
          <label>密码<input v-model="copyPassword" type="password" autocomplete="off" /></label>
          <button @click="copyAction('login')">核验并打开原副本</button>
          <button v-if="copySite" data-d1="copy-resume" :disabled="!copyTeacher || !copyPassword"
            @click="copyAction('resume')">以原登录名和密码重开本设备已授权副本（支持离线）</button>
        </template>
        <template v-else-if="copySession">
          <p>{{ copySession.identity.teacher }} / {{ copySession.identity.profile_id }} / {{ copySession.identity.date }}</p>
          <p v-if="copySession.mode && !copySession.ready">{{ copySession.mode === 'local' ? '仅本机，不上传个人资料' :
            copySession.mode === 'unset' ? '请明确选择并确认，当前不上传' : '副本尚未就绪，请联网核验' }}</p>
          <details v-if="copySession.materials_enabled" data-d1="offline-materials" open>
            <summary>学期离线资料 · 本学期文字、版本和配置自动准备，往期和原图按需下载</summary>
            <p role="status" data-d1="offline-notice">{{ materialNotice || materialMessages[copySession.material_error || ''] ||
              (copySession.offline ? '离线，仅可打开已在本机的项目' : '') }}</p>
            <fieldset :disabled="!!reviewMode || changingMode">
              <button data-d1="offline-refresh" @click="materialAction('catalog')">刷新本学期清单</button>
              <template v-if="catalog">
                <button v-for="t in catalog.terms" :key="t.term_id" data-d1="offline-term"
                  @click="materialAction('catalog', t.term_id, '', !!copySession?.offline)">
                  {{ t.name }}{{ t.term_id === catalog.current_term_id ? '（本学期）' : '' }}</button>
                <p v-if="catalog.config">{{ catalog.config.term_name }} · 班级 {{ catalog.config.class_id }} · 校历 {{ catalog.config.calendar }}</p>
                <p v-else>所选学期尚未下载，联网后请重新选择。</p>
                <template v-if="catalog.manifest_id">
                  <p data-d1="offline-progress">已完成 {{ catalog.done }}/{{ catalog.items.length }} ·
                    待下载 {{ catalog.items.filter(i => i.status === 'pending').length }} ·
                    缺件 {{ catalog.items.filter(i => i.status === 'missing').length }} ·
                    {{ catalog.complete && !copySession.material_error && !materialNotice ? '整学期已就绪' : '整学期未就绪' }}</p>
                  <button data-d1="offline-prepare" @click="materialAction('prepare', catalog!.term_id)">
                    {{ preparing ? '准备中' : '准备或续传整学期（含获准原图）' }}</button>
                  <ul><li v-for="i in catalog.items" :key="i.key" data-d1="offline-item">
                    {{ i.attachment_id ? '原图 ' + i.attachment_id : '正文' }} · {{ i.record_id }} · 版本 {{ i.version }} · {{ i.size }} 字节
                    <button v-if="i.status === 'ready'" data-d1="offline-open" @click="materialAction('open-item', catalog!.term_id, i.key)">已在本机，打开</button>
                    <button v-else-if="i.status === 'pending'" data-d1="offline-fetch" @click="materialAction('fetch', catalog!.term_id, i.key)">尚未下载，按需获取</button>
                    <span v-else>缺件，暂不可用</span>
                  </li></ul>
                  <template v-if="catalog.opened">
                    <pre v-if="catalog.opened.body !== undefined" data-d1="offline-text">{{ catalog.opened.body }}</pre>
                    <img v-else-if="catalog.opened.data_b64" data-d1="offline-image" alt="已核验的本机原图"
                      style="max-width:100%;max-height:400px" :src="'data:' + catalog.opened.mime + ';base64,' + catalog.opened.data_b64"
                      @error="materialNotice = '图片无法打开，请重新核验资料'" />
                  </template>
                </template>
              </template>
              <p v-else>本学期资料尚未就绪</p>
            </fieldset>
          </details>
          <fieldset v-if="copySession.personal_schema === 1" data-d1="personal-daily"
            :disabled="!!reviewMode || changingMode || copyEnding">
            <legend>其他日期的个人计划</legend>
            <label>日期<input type="date" data-d1="personal-date" v-model="personalDate"
              :disabled="personalDirty" @change="personalView = null; personalNotice = ''; personalText = ''" /></label>
            <button data-d1="personal-read" :disabled="personalDirty" @click="personalAction('read')">重读本机</button>
            <button data-d1="personal-pull" :disabled="personalDirty" @click="personalAction('pull')">取回下一批</button>
            <p role="status" data-d1="personal-notice">{{ personalNotice }}</p>
            <template v-if="personalView && personalView.date === personalDate">
              <p data-d1="personal-state">{{ personalView.status === 'pending' && copySession.mode === 'auto' ?
                '本机已保存，待自动同步' : dailyLabels[personalView.status] }} · 基准 {{ personalView.baseline }} ·
                已应用位置 {{ personalView.position }} · {{ personalView.more ? '还有下一页' : '' }}
                {{ personalView.deleted ? '已收到删除标记，禁止复活' : '' }}
                <span data-d1="personal-op">{{ personalView.op_no || personalView.remote?.op_no }}</span></p>
              <textarea data-d1="personal-body" autocomplete="off" rows="4" maxlength="100000" v-model="personalText"
                :readonly="personalView.pending || personalView.deleted || personalView.status === 'conflict' || personalView.more"
                @input="stagePersonal" />
              <button data-d1="personal-save" :disabled="!personalText || personalView.pending || personalView.deleted ||
                personalView.status === 'conflict' || personalView.more || (!personalDirty && !personalView.draft)"
                @click="personalAction('save')">保存日期版本到本机</button>
              <button data-d1="personal-upload" :disabled="personalView.status !== 'pending' || personalView.more"
                @click="personalAction('upload')">立即上传该日期</button>
              <button data-d1="personal-lookup" :disabled="personalDirty" @click="personalAction('lookup')">核对原号和版本</button>
              <pre v-if="personalView.remote && !personalView.deleted" data-d1="personal-remote">园所版本 {{ personalView.remote.version }}：{{ personalView.remote.body }}</pre>
            </template>
          </fieldset>
          <template v-if="!copySession.mode || copySession.ready">
          <p v-if="copySession.mode" data-d1="copy-state">{{ copyDirty ? '当前输入未保存' :
            copyNext ? (copyNext.status === 'pending' ? '本机已保存，' + modeLabel[copySession.mode] :
            copyLabels[copyNext.status]) : copyLast ? '已同步' : '已接收园所正文' }}</p>
          <textarea v-model="copyBody" :readonly="copyEnding || !!reviewMode" data-d1="copy-body" autocomplete="off"
            maxlength="100000" @input="stageCopy" />
          <button :disabled="!copyDirty || !copyBody" @click="copyAction('save')">保存在线副本到本机</button>
          <button :disabled="copyDirty || !!reviewMode || changingMode || !copyNext || !['pending','failed'].includes(copyNext.status)"
            @click="copyAction('upload')">立即上传</button>
          <button :disabled="copyDirty || !!reviewMode || copyNext?.status !== 'unknown'" @click="copyAction('lookup')">查原号</button>
          <button @click="copyAction('read')">重读本机版本</button>
          <details v-for="v in copySession.versions" :key="v.op_no">
            <summary>本机版本 {{ v.local_version }} · {{ v.op_no }} / 基准 {{ v.baseline }} · {{ v.status === 'pending' && copySession.mode === 'auto' ? '本机已保存，待自动同步' : copyLabels[v.status] }}</summary>
            <pre>{{ v.body }}</pre>
            <pre v-if="v.remote_version">园所版本 {{ v.remote_version }}：{{ v.remote_body }}</pre>
          </details>
          </template>
          <button :disabled="copyDirty" @click="copyAction('logout')">退出并换号</button>
        </template>
      </fieldset>
    </details>
    <div
      v-if="bootState !== 'connecting' && bootState !== 'error'"
      class="d1-theme-bar"
      data-d1="theme-bar"
    >
      <ThemeToggle
        :mode="themeMode"
        :disabled="themeDisabled"
        :pending="themeStatus === 'saving'"
        @change="(mode) => themeController.setMode(mode)"
      />
      <el-button
        v-if="themeStatus === 'unsaved' || themeStatus === 'conflict' || themeStatus === 'unknown'"
        size="small"
        text
        data-d1="theme-retry"
        @click="() => void themeController.retry()"
      >
        重试保存主题
      </el-button>
    </div>
    <el-alert
      v-if="maintenanceNotice && bootState !== 'connecting' && bootState !== 'error'"
      type="success"
      :closable="false"
      show-icon
      class="maintenance-notice"
      data-d1="restore-notice"
      :title="maintenanceNotice"
    />
    <div v-if="bootState === 'connecting'" class="centered" data-d1="connecting">
      正在连接本地服务…
    </div>
    <el-result
      v-else-if="bootState === 'error'"
      icon="error"
      title="无法启动"
      :sub-title="bootError"
      data-d1="boot-error"
    />
    <SetupView
      v-else-if="bootState === 'uninitialized'"
      :context="context"
      :setup-services-seen="setupServicesSeen"
      :nextcloud-installed="nextcloudInstalled"
      @initialized="updateContext"
      @open-maintenance="openMaintenance"
      @services-seen="() => void markSetupServicesSeen()"
    />
    <template v-else>
      <div class="d1-shell">
        <aside class="d1-left-rail" data-d1="left-rail" aria-label="左侧导航">
          <el-button
            v-if="railBackVisible"
            class="d1-rail-back"
            data-d1="rail-back-workbench"
            :disabled="closeLocked"
            @click="goModule('workbench')"
          >
            返回工作台
          </el-button>
          <div class="d1-rail-group">
            <div class="d1-rail-heading d1-rail-heading-row">
              <span>模块</span>
              <el-button
                link
                size="small"
                data-d1="module-nav-toggle"
                :disabled="closeLocked"
                @click="moduleNavExpanded = !moduleNavExpanded"
              >
                {{ moduleNavExpanded ? '收起' : '展开' }}
              </el-button>
            </div>
            <nav
              v-if="bootState === 'ready' && moduleNavExpanded"
              class="kgm-module-nav"
              data-d1="module-nav"
              aria-label="应用模块"
            >
        <el-button
          size="small"
          data-d1="module-nav-workbench"
          :type="activeModule === 'workbench' ? 'primary' : ''"
          :class="{ 'kgm-module-nav-active': activeModule === 'workbench' }"
          :aria-current="activeModule === 'workbench' ? 'page' : undefined"
          :disabled="closeLocked"
          @click="goModule('workbench')"
        >
          工作台
        </el-button>
        <el-button
          size="small"
          data-d1="module-nav-todos"
          :type="activeModule === 'todos' ? 'primary' : ''"
          :class="{ 'kgm-module-nav-active': activeModule === 'todos' }"
          :aria-current="activeModule === 'todos' ? 'page' : undefined"
          :disabled="closeLocked"
          @click="goModule('todos')"
        >
          个人待办
        </el-button>
        <el-button
          size="small"
          data-d1="module-nav-daily"
          :type="activeModule === 'daily' ? 'primary' : ''"
          :class="{ 'kgm-module-nav-active': activeModule === 'daily' }"
          :aria-current="activeModule === 'daily' ? 'page' : undefined"
          :disabled="closeLocked"
          @click="goModule('daily')"
        >
          日计划
        </el-button>
        <el-button
          size="small"
          data-d1="module-nav-weekly"
          :type="activeModule === 'weekly' ? 'primary' : ''"
          :class="{ 'kgm-module-nav-active': activeModule === 'weekly' }"
          :aria-current="activeModule === 'weekly' ? 'page' : undefined"
          :disabled="closeLocked"
          @click="goModule('weekly')"
        >
          周计划
        </el-button>
        <el-button
          v-if="moduleEnabled('observations')"
          size="small"
          data-d1="module-nav-observations"
          :type="activeModule === 'observations' ? 'primary' : ''"
          :class="{ 'kgm-module-nav-active': activeModule === 'observations' }"
          :aria-current="activeModule === 'observations' ? 'page' : undefined"
          :disabled="closeLocked"
          @click="goModule('observations')"
        >
          游戏观察
        </el-button>
        <el-button
          v-if="moduleEnabled('listening')"
          size="small"
          data-d1="module-nav-listening"
          :type="activeModule === 'listening' ? 'primary' : ''"
          :class="{ 'kgm-module-nav-active': activeModule === 'listening' }"
          :aria-current="activeModule === 'listening' ? 'page' : undefined"
          :disabled="closeLocked"
          @click="goModule('listening')"
        >
          一对一倾听
        </el-button>
        <el-button
          v-if="moduleEnabled('curriculum')"
          size="small"
          data-d1="module-nav-curriculum"
          :type="activeModule === 'curriculum' ? 'primary' : ''"
          :class="{ 'kgm-module-nav-active': activeModule === 'curriculum' }"
          :aria-current="activeModule === 'curriculum' ? 'page' : undefined"
          :disabled="closeLocked"
          @click="goModule('curriculum')"
        >
          课程审议
        </el-button>
        <el-button
          size="small"
          data-d1="module-nav-collaboration"
          :type="activeModule === 'collaboration' ? 'primary' : ''"
          :class="{ 'kgm-module-nav-active': activeModule === 'collaboration' }"
          :aria-current="activeModule === 'collaboration' ? 'page' : undefined"
          :disabled="closeLocked"
          @click="goModule('collaboration')"
        >
          在线协作
        </el-button>
        <el-button
          size="small"
          data-d1="module-nav-settings"
          :type="activeModule === 'settings' ? 'primary' : ''"
          :class="{ 'kgm-module-nav-active': activeModule === 'settings' }"
          :aria-current="activeModule === 'settings' ? 'page' : undefined"
          :disabled="closeLocked"
          @click="goModule('settings')"
        >
          设置
        </el-button>
            </nav>
            <div
              v-if="bootState === 'ready' && !moduleNavExpanded"
              class="d1-rail-current"
              data-d1="module-nav-collapsed"
            >
              <div class="d1-rail-current-label">当前：{{ activeModuleLabel }}</div>
            </div>
          </div>
          <div class="d1-rail-group">
            <div class="d1-rail-heading">当前页面</div>
            <div
              id="d1-page-navigation"
              class="d1-page-navigation"
              data-d1="page-navigation"
            ></div>
          </div>
        </aside>
        <main class="d1-content">
      <WorkbenchView
        v-if="view.name === 'workbench'"
        ref="workbenchRef"
        :context="context!"
        :nextcloud-installed="nextcloudInstalled"
        :panel="view.panel ?? 'home'"
        :frozen="closeLocked"
        :todo-store="todoStore"
        @open-todos="() => void openTodosFromWorkbench()"
        @open-editor="openEditorFromWorkbench"
        @open-weekly-plans="() => void openWeeklyPlansFromWorkbench()"
        @open-observations="openObservationsFromWorkbench"
        @open-listening="(termId) => void openListeningFromWorkbench(termId)"
        @open-curriculum="openCurriculumFromWorkbench"
        @open-settings="openSettingsView"
        @check-update="openUpdateManual"
        @open-feedback="openFeedback"
        @reload-context="reloadContext"
      />
      <ObservationsView
        v-else-if="view.name === 'observations'"
        :context="context!"
        :frozen="closeLocked"
        :preselect="observationsPreselect"
        @open-observation="openObservationFromList"
        @back="() => (view = { name: 'workbench', panel: 'home' })"
        @busy="(value) => (observationsBusy = value)"
        @preselect-consumed="observationsPreselect = null"
      />
      <ObservationEditorView
        v-else-if="view.name === 'observation-editor'"
        :key="view.observationId"
        :context="context!"
        :observation-id="view.observationId"
        :frozen="closeLocked"
        :navigation-target="PAGE_NAVIGATION_TARGET"
        @register-editor="registerEditor"
        @request-export="requestObservationExport"
        @leave="(kind, run) => void leaveForAction(kind, run)"
        @refresh-context="reloadContext"
        @busy="setEditorBusy"
      />
      <ListeningRecordsView
        v-else-if="view.name === 'listening-records'"
        ref="listeningListRef"
        :context="context!"
        :initial-term-id="view.termId ?? listeningTermId"
        :frozen="closeLocked"
        :disabled="closeLocked || maintenanceLocked"
        :profile-epoch="profileEpoch"
        @open-record="(recordId) => void openListeningRecordFromList(recordId)"
        @back="() => void backFromListeningList()"
        @busy="onListeningListBusy"
        @term-change="(termId) => (listeningTermId = termId)"
        @register-editor="registerListeningList"
      />
      <ListeningEditorView
        v-else-if="view.name === 'listening-editor'"
        ref="listeningEditorRef"
        :key="view.recordId"
        :context="context!"
        :record-id="view.recordId"
        :frozen="closeLocked"
        :disabled="closeLocked || maintenanceLocked"
        :profile-epoch="profileEpoch"
        :navigation-target="PAGE_NAVIGATION_TARGET"
        @register-editor="registerListeningEditor"
        @busy="onListeningEditorBusy"
        @back="() => void backFromListeningEditor()"
        @open-settings="() => void openSettingsFromListening()"
      />
      <CurriculumPlansView
        v-else-if="view.name === 'curriculum-plans'"
        :frozen="closeLocked"
        :disabled="closeLocked || maintenanceLocked"
        :profile-epoch="profileEpoch"
        @back="() => void backFromCurriculumList()"
        @open-record="openCurriculumRecord"
      />
      <CurriculumEditorView
        v-else-if="view.name === 'curriculum-editor'"
        ref="curriculumEditorRef"
        :key="view.recordId"
        :record-id="view.recordId"
        :is-new="view.isNew"
        :initial-defaults="view.defaults ?? null"
        :frozen="closeLocked"
        :disabled="closeLocked || maintenanceLocked"
        :profile-epoch="profileEpoch"
        :default-age-group="context?.class?.grade ?? ''"
        :navigation-target="PAGE_NAVIGATION_TARGET"
        @register-editor="registerCurriculumEditor"
        @busy="onCurriculumEditorBusy"
        @back="() => void backFromCurriculumEditor()"
      />
      <div v-else-if="view.name === 'weekly-plans'" class="weekly-plans-page">
        <el-button
          class="d1-page-back"
          data-d1="weekly-back"
          :disabled="closeLocked || maintenanceLocked"
          @click="() => void leaveForAction('calendar', goWorkbench)"
        >
          返回工作台
        </el-button>
        <WeeklyPlansView
          :disabled="closeLocked || maintenanceLocked"
          :create-preset="weeklyCreatePreset"
          @open="(planId) => void openWeeklyEditorFromList(planId)"
          @busy="onWeeklyListBusy"
          @preset-consumed="weeklyCreatePreset = null"
        />
      </div>
      <WeeklyPlanEditorView
        v-else-if="view.name === 'weekly-editor'"
        :key="view.planId"
        ref="weeklyEditorRef"
        :plan-id="view.planId"
        :disabled="closeLocked || maintenanceLocked"
        :profile-epoch="profileEpoch"
        :host="pageHost"
        :navigation-target="PAGE_NAVIGATION_TARGET"
        @register-editor="registerWeeklyEditor"
        @busy="onWeeklyEditorBusy"
        @back="() => void backFromWeeklyEditor()"
        @navigate-week="(payload) => void openAdjacentWeeklyWeek(payload)"
      />
      <EditorView
        v-else-if="view.name === 'editor'"
        :key="`${view.planDate}:${view.mode}:${view.planId ?? ''}`"
        :context="context!"
        :plan-date="view.planDate"
        :initial-mode="view.mode"
        :plan-id="view.planId"
        :frozen="closeLocked"
        :navigation-target="PAGE_NAVIGATION_TARGET"
        @register-editor="registerEditor"
        @leave="(kind, run) => void leaveForAction(kind, run)"
        @open-settings="onEditorOpenSettings"
        @open-editor="(date, mode, planId) => view = { name: 'editor', planDate: date, mode, planId }"
        @refresh-context="reloadContext"
        @export-busy="(value) => exportBusy = value"
      />
      <SettingsView
        v-else-if="view.name === 'settings'"
        ref="settingsViewRef"
        :context="context!"
        :frozen="closeLocked"
        :section="view.section ?? null"
        :focus-prompt="view.focusPrompt ?? ''"
        :reload-context="reloadContext"
        :update-status="updateStatus"
        :update-operation-busy="updateOperationBusy"
        :update-switching="updateSwitching"
        :navigation-target="PAGE_NAVIGATION_TARGET"
        :nextcloud-installed="nextcloudInstalled"
        :maintenance-busy="maintenanceBusy || maintenanceBlocking"
        @backup-section="backupPanelView = $event"
        @backup-open="moduleNavExpanded = false"
        @draft-active="(active) => settingsDraftActive = active"
        @draft-targets="(targets) => settingsDraftTargets = targets"
        @section="onSettingsSection"
        @leave="onSettingsLeave"
        @replay-setup="setupReplayOpen = true"
        @check-update="checkForUpdateFromSettings"
        @update-download="() => void downloadUpdate()"
        @update-cancel="() => void cancelUpdate()"
        @update-retry="retryUpdate"
        @update-install="() => void installUpdate()"
        @update-switch-channel="(channel) => void switchUpdateChannel(channel)"
        @update-refresh="() => void refreshUpdateStatus()"
      >
        <template #backup-panel>
          <BackupRestorePanel
            embedded
            :view="backupPanelView"
            :open="true"
            :mode="maintenanceMode"
            :host="maintenanceHost"
            :frozen="closeLocked"
            @update:open="maintenanceOpen = $event"
            @busy="maintenanceBusy = $event"
            @blocking="maintenanceBlocking = $event"
            @recovered="onMaintenanceRecovered"
            @completed="onMaintenanceCompleted"
          />
        </template>
      </SettingsView>
        </main>
      </div>
    </template>

    <el-dialog
      v-model="setupReplayOpen"
      title="重新检查 AI、自动保存与备份设置"
      width="min(720px, 94vw)"
      :close-on-click-modal="false"
      :before-close="onSetupReplayBeforeClose"
      destroy-on-close
      data-d1="setup-replay-dialog"
      @closed="setupReplayBusy = false"
    >
      <SetupServicesStep
        mode="replay"
        :frozen="closeLocked"
        :profile-id="context?.profile?.id ?? ''"
        @busy="setupReplayBusy = $event"
        @finished="
          setupReplayOpen = false;
          ElMessage.success('设置已检查；未明确修改的项目保持不变')
        "
      />
    </el-dialog>

    <!-- Standalone (setup/recovery) keeps the dialog path; normal Settings
         embeds the same controller through the slot above. -->
    <BackupRestorePanel
      v-if="maintenanceOpen && bootState === 'uninitialized'"
      :open="maintenanceOpen"
      :mode="maintenanceMode"
      :host="maintenanceHost"
      :frozen="closeLocked"
      @update:open="maintenanceOpen = $event"
      @busy="maintenanceBusy = $event"
      @blocking="maintenanceBlocking = $event"
      @recovered="onMaintenanceRecovered"
      @completed="onMaintenanceCompleted"
    />

    <GuidanceOverlay
      :view="guidanceView"
      :subview="guidanceSubview"
      :nextcloud-installed="nextcloudInstalled"
      :auto-show="guideAutoShow"
      :auto-ready="guideAutoReady"
      @auto-seen="() => void markGuideSeen()"
    />

    <el-card
      v-if="blockedDraftNotice"
      class="section blocked-draft-notice"
      shadow="never"
      data-d1="blocked-draft-notice"
    >
      <template #header>当前有未完成的设置</template>
      <p>{{ blockedDraftNotice.message }}</p>
      <div class="blocked-targets">
        <el-button
          v-for="target in blockedDraftNotice.targets ?? []"
          :key="blockedTargetKey(target)"
          size="small"
          :data-d1="`blocked-target-${blockedTargetKey(target)}`"
          @click="goToBlockedTarget(target)"
        >
          前往处理：{{ blockedTargetLabel(target) }}
        </el-button>
      </div>
      <el-button size="small" text @click="dismissBlockedDraft">稍后处理</el-button>
    </el-card>

    <el-dialog
      :model-value="closeChoiceVisible"
      title="有 AI 任务正在进行"
      width="480px"
      :close-on-click-modal="false"
      :close-on-press-escape="false"
      :show-close="false"
      data-d1="close-task-choice"
    >
      <p>关闭窗口前请选择如何处理未完成的 AI 任务：</p>
      <ul class="close-choice-list">
        <li><strong>继续等待</strong>：取消本次关闭，任务继续运行，可稍后再关闭。</li>
        <li>
          <strong>停止等待并退出</strong>：撤销未发送任务的许可，可能已发送的记为结果不明；
          不承诺撤回供应商已开始的处理。
        </li>
      </ul>
      <template #footer>
        <el-button data-d1="close-keep-waiting" @click="resolveCloseTaskChoice('keep_waiting')">
          继续等待
        </el-button>
        <el-button type="warning" data-d1="close-stop-exit" @click="resolveCloseTaskChoice('stop_and_exit')">
          停止等待并退出
        </el-button>
      </template>
    </el-dialog>

    <UpdatePanel
      v-model:open="updateOpen"
      :status="updateStatus"
      :frozen="closeLocked"
      :operation-busy="updateOperationBusy"
      :switching="updateSwitching"
      @check="() => void checkForUpdate(true)"
      @download="() => void downloadUpdate()"
      @cancel="() => void cancelUpdate()"
      @retry="retryUpdate"
      @install="() => void installUpdate()"
      @switch-channel="(channel) => void switchUpdateChannel(channel)"
      @refresh="() => void refreshUpdateStatus()"
    />

  </div>
  <div v-else-if="gardenUi.enabled" class="d1-page d1-web-page" data-d1="web-workbench"
    :data-web-state="gardenUi.ready ? 'ready' : 'locked'">
    <section class="d1-web-panel" aria-label="园所日计划">
      <strong>园所日计划</strong>
      <p role="status">{{ gardenUi.notice }}</p>
      <details v-if="!gardenUi.ready && enroll" data-d1="kg-registration">
        <summary>注册、审核状态与本人选班</summary>
        <fieldset :disabled="enroll.busy || gardenUi.busy">
          <label>园所<select v-model="enroll.site"><option value="S1">甲园</option><option value="S2">乙园</option></select></label>
          <label>登录名<input v-model="enroll.account" autocomplete="off" /></label>
          <label>显示姓名<input v-model="enroll.display_name" autocomplete="off" /></label>
          <label>密码<input v-model="enroll.password" type="password" autocomplete="off" /></label>
          <button @click="registration.submit('register')">申请注册</button>
          <button @click="registration.submit('status')">查询审核状态</button>
          <template v-if="enroll.choices.length && enroll.owner === enroll.account">
            <select v-model="enroll.class_id" aria-label="本人选择班级">
              <option disabled value="">请选择班级</option>
              <option v-for="c in enroll.choices" :key="c.class_id" :value="c.class_id">{{ c.name }}</option>
            </select>
            <button :disabled="!enroll.class_id" @click="registration.submit('class')">确认本人选班</button>
          </template>
          <p role="status">{{ enroll.notice }}</p>
        </fieldset>
      </details>
      <form v-if="!gardenUi.ready" autocomplete="off" @submit.prevent="registration.clear(); garden.login()">
        <label>教师<input v-model="gardenUi.teacher" data-d1="kg-teacher" /></label>
        <label>密码<input v-model="gardenUi.password" type="password" data-d1="kg-password" /></label>
        <label>首次设备配对码<input v-model="gardenUi.pairing" type="password" data-d1="kg-pairing" /></label>
        <label><input v-model="gardenUi.temporary" type="checkbox" :disabled="gardenUi.busy"
          data-d1="web-temporary-toggle" />公共电脑临时使用</label>
        <button :disabled="gardenUi.busy" data-d1="kg-login">登录</button>
        <button type="button" :disabled="gardenUi.busy" @click="registration.clear(); garden.login(true)">重验当前会话</button>
      </form>
      <template v-else>
        <p data-d1="web-identity">{{ gardenUi.identity }}</p>
        <p v-if="gardenUi.temporary" data-d1="web-temporary-note">临时使用：输入只留在本页，关闭或刷新后无法恢复。</p>
        <p v-else>暂存完成前强退、清除站点数据、换配置或丢失设备都可能丢稿。公共电脑请使用临时页面。</p>
        <fieldset v-if="webDaily.enabled" data-d1="personal-daily" :disabled="gardenUi.busy || webDaily.busy">
          <legend>其他日期的个人计划 · 输入仅留本页，未确认前请勿关闭或刷新</legend>
          <label>日期<input type="date" data-d1="personal-date" v-model="webDaily.date" :disabled="webDaily.dirty" /></label>
          <button data-d1="personal-pull" @click="garden.daily.run('pull')">取回日期计划</button>
          <p role="status" data-d1="personal-notice">{{ webDaily.notice }}</p>
          <template v-if="webDaily.loaded && webDaily.loaded === webDaily.date">
            <p data-d1="personal-state">{{ dailyLabels[webDaily.status] }} · 基准 {{ webDaily.baseline }}
              {{ webDaily.remote?.kind === 'delete' ? '已收到删除标记，禁止复活' : '' }}
              <span data-d1="personal-op">{{ webDaily.op || webDaily.remote?.op_no }}</span></p>
            <textarea data-d1="personal-body" rows="4" autocomplete="off" maxlength="100000" v-model="webDaily.body"
              :readonly="webDaily.remote?.kind === 'delete' || ['unknown','conflict'].includes(webDaily.status)"
              @input="garden.daily.edit()" />
            <button data-d1="personal-save" :disabled="!webDaily.body || webDaily.status !== 'draft' || webDaily.remote?.kind === 'delete'"
              @click="garden.daily.run('save')">提交日期版本</button>
            <button data-d1="personal-lookup" @click="garden.daily.run('lookup')">核对原号和版本</button>
            <pre v-if="webDaily.remote?.kind === 'upsert'" data-d1="personal-remote">园所版本 {{ webDaily.remote.version }}：{{ webDaily.remote.body }}</pre>
          </template>
        </fieldset>
        <p data-d1="web-save-state" :data-save="gardenUi.state">{{ gardenLabels[gardenUi.state] }}</p>
        <fieldset :disabled="gardenUi.busy || gardenUi.input.submitted">
          <label>正文<textarea v-model="gardenUi.input.draft" class="d1-web-draft" rows="6"
            autocomplete="off" data-d1="web-draft" @input="garden.edit()" /></label>
          <label>原操作号<input v-model="gardenUi.input.op_no" maxlength="32"
            data-d1="web-op-no" @input="garden.edit()" /></label>
          <label>基准版本<input v-model.number="gardenUi.input.baseline" type="number" min="1"
            data-d1="web-baseline" @input="garden.edit()" /></label>
          <button v-if="!gardenUi.temporary" data-d1="web-submit" @click="garden.submit()">提交正文</button>
        </fieldset>
        <button v-if="gardenUi.input.submitted" data-d1="web-lookup" :disabled="gardenUi.busy"
          @click="garden.submit(true)">按原号核对</button>
        <button :disabled="gardenUi.busy" data-d1="web-discard" @click="garden.discard">放弃本页输入</button>
        <button v-if="!gardenUi.temporary" :disabled="gardenUi.busy || gardenUi.risk || webDaily.dirty || webDaily.busy"
          data-d1="kg-rotate" @click="garden.rotate">换钥</button>
        <button data-d1="kg-logout" :disabled="webDaily.dirty || webDaily.busy" @click="garden.logout">退出本设备</button>
        <div v-if="gardenUi.choices.length" data-d1="web-chooser">
          <div v-for="item in gardenUi.choices" :key="item.rid" :data-rid="item.rid" data-d1="web-chooser-draft">
            <pre data-d1="web-chooser-text">{{ item.draft }}</pre>
            <span data-d1="web-chooser-op">{{ item.op_no }} / 基准 {{ item.baseline }}</span>
            <button :disabled="gardenUi.busy || !!gardenUi.input.draft" data-d1="web-chooser-adopt"
              @click="garden.choose(item, false)">保留并继续此稿</button>
            <button :disabled="gardenUi.busy || !!gardenUi.input.draft || item.submitted"
              data-d1="web-chooser-saveas" @click="garden.choose(item, true)">另存独立草稿</button>
          </div>
        </div>
      </template>
    </section>
  </div>
  <div
    v-else
    class="d1-page d1-web-page"
    data-d1="web-workbench"
    :data-web-state="webState"
    :data-web-session="webIdentity ? String(webIdentity.session_generation) : ''"
  >
    <section class="d1-web-panel" aria-label="浏览器合成身份工作台">
      <header class="d1-web-head">
        <strong>教师工作台 · 浏览器合成身份</strong>
        <span
          class="d1-web-badge"
          data-d1="web-capabilities"
          data-bridge="false"
          data-host-files="false"
          data-update="false"
          data-maintenance="false"
          data-local-api="false"
        >无本机能力</span>
      </header>
      <p class="d1-web-loss-note" data-d1="web-loss-note">{{ webLossNote }}</p>
      <div v-if="webState === 'connecting'" class="centered" data-d1="web-connecting">正在核对合成会话…</div>
      <el-result
        v-else-if="webState !== 'ready'"
        icon="warning"
        :title="webState === 'unauthenticated' ? '未登录' : webState === 'revoked' ? '会话已撤销' : webState === 'rejected' ? '会话被拒绝' : webState === 'invalid' ? '会话无效' : webState === 'expired' ? '恢复授权已到期或无效' : webState === 'locked' ? '本页已锁定' : '会话结果未知'"
        :sub-title="webState === 'unauthenticated' ? '请通过合成登录边界重新进入' : webState === 'revoked' ? '当前会话已撤销，输入未显示；同一身份重新核验通过后恢复' : webState === 'rejected' ? '来源或会话未通过核验' : webState === 'invalid' ? '会话响应无效，已拒绝' : webState === 'expired' ? '原稿密文已保留并锁定，本页不显示旧稿；请重新核验本人与本设备后恢复' : webState === 'locked' ? '本页输入已隐藏锁定（未结束服务器会话）；重新核验同一身份后可恢复' : '会话边界结果未知，请稍后重新核对'"
        data-d1="web-auth-error"
        :data-web-error="webState"
      />
      <template v-else>
        <dl class="d1-web-identity" data-d1="web-identity">
          <div><dt>站点</dt><dd data-web-field="site">{{ webIdentity?.site }}</dd></div>
          <div><dt>园所</dt><dd data-web-field="kindergarten">{{ webIdentity?.kindergarten }}</dd></div>
          <div><dt>教师</dt><dd data-web-field="teacher">{{ webIdentity?.teacher }}</dd></div>
          <div><dt>班级</dt><dd data-web-field="class_id">{{ webIdentity?.class_id }}</dd></div>
          <div><dt>档案</dt><dd data-web-field="profile_id">{{ webIdentity?.profile_id }}</dd></div>
          <div><dt>设备</dt><dd data-web-field="device">{{ webIdentity?.device }}</dd></div>
          <div><dt>会话代次</dt><dd data-web-field="session_generation">{{ webIdentity?.session_generation }}</dd></div>
          <div><dt>编辑器代次</dt><dd data-web-field="editor_generation">{{ webIdentity?.editor_generation }}</dd></div>
          <div><dt>日期</dt><dd data-web-field="date">{{ webIdentity?.date }}</dd></div>
        </dl>
        <div class="d1-web-mode" data-d1="web-mode">
          <label class="d1-web-temp-label" for="d1-web-temporary">
            <input
              id="d1-web-temporary"
              type="checkbox"
              data-d1="web-temporary-toggle"
              :checked="webTemporaryMode"
              :disabled="webState !== 'ready' || webSubmitInFlight"
              @change="updateWebTemporary"
            />
            公共电脑临时使用（输入只留在本页，不暂存本设备）
          </label>
          <span class="d1-web-temp-note" data-d1="web-temporary-note">{{ webTemporaryMode ? '临时使用中：输入只留在本页，关闭或刷新后不会恢复，请自行保存。' : '常用设备：未提交的输入会自动加密暂存到本机，重验本人与本设备后可恢复。公共电脑请另开新页面访问 /web.html?temporary=1。' }}</span>
          <span v-if="webTemporaryNotice" class="d1-web-temp-notice" data-d1="web-temp-refuse">{{ webTemporaryNotice }}</span>
        </div>
        <div class="d1-web-save" data-d1="web-save-state" :data-save="webSaveState()">{{ webSaveStateLabel() }}</div>
        <label class="d1-web-draft-label" for="d1-web-draft">{{ webDraftLabel }}</label>
        <textarea
          id="d1-web-draft"
          :value="webDraft"
          class="d1-web-draft"
          data-d1="web-draft"
          rows="3"
          :readonly="webSubmittedOp !== null || webSubmitInFlight"
          :placeholder="webDraftPlaceholder"
          @input="updateWebDraft"
        ></textarea>
        <div v-if="webChooserDrafts.length > 0" class="d1-web-chooser" data-d1="web-chooser">
          <p class="d1-web-chooser-title" data-d1="web-chooser-title">本设备上有 {{ webChooserDrafts.length }} 份已暂存草稿：请选择保留哪一份继续，或另存为独立草稿（不会覆盖任何一份）。</p>
          <div
            v-for="d in webChooserDrafts"
            :key="d.rid"
            class="d1-web-chooser-row"
            data-d1="web-chooser-draft"
            :data-rid="d.rid"
            :data-submitted="d.submitted ? 'true' : 'false'"
          >
            <pre class="d1-web-chooser-text" data-d1="web-chooser-text">{{ d.draft }}</pre>
            <span data-d1="web-chooser-op">{{ d.opNo || '（无原号）' }} / 基准 {{ d.baseline }}</span>
            <span v-if="d.submitted" data-d1="web-chooser-pending">待核</span>
            <el-button
              data-d1="web-chooser-adopt"
              :disabled="webDraft !== '' || webSubmittedOp !== null || webSubmitInFlight"
              @click="adoptWebChooserDraft(d)"
            >保留并继续此稿</el-button>
            <el-button
              data-d1="web-chooser-saveas"
              :disabled="d.submitted || webSubmitInFlight"
              @click="() => void saveAsWebChooserDraft(d)"
            >另存为独立草稿</el-button>
          </div>
          <span v-if="webSaveAsNotice" class="d1-web-temp-note" data-d1="web-saveas-notice">{{ webSaveAsNotice }}</span>
        </div>
        <div v-if="webRecovery" class="d1-web-recovery" data-d1="web-recovery" data-enabled="true">
          <span class="d1-web-seal-state" data-d1="web-seal-state" :data-seal="webSealState">{{
            webSealState === 'sealing' ? '密封中…'
            : webSealState === 'restoring' ? '恢复核验中…'
            : webSealState === 'sealed' ? '已密封（重验本页可恢复；正文无服务端备份，注意保护）'
            : webSealState === 'failed' ? '密封失败：输入未落稳，离开将丢失'
            : webSealState === 'conflict' ? '封套已被他处更新：本次未写入，输入保留'
            : '待输入（未密封）'
          }}</span>
          <label class="d1-web-op-label" for="d1-web-op-no">原号</label>
          <!-- manual input events only: programmatic recovery fills must not
               schedule an auto-seal (see updateWebOpNo) -->
          <input
            id="d1-web-op-no"
            :value="webOpNoInput"
            class="d1-web-op-input"
            data-d1="web-op-no"
            autocomplete="off"
            :disabled="webSubmittedOp !== null || webSubmitInFlight"
            placeholder="如 O1"
            @input="updateWebOpNo"
          />
          <label class="d1-web-op-label" for="d1-web-baseline">基准</label>
          <input
            id="d1-web-baseline"
            :value="webBaselineInput"
            class="d1-web-op-input"
            data-d1="web-baseline"
            type="number"
            min="1"
            step="1"
            :disabled="webSubmittedOp !== null || webSubmitInFlight"
            @input="updateWebBaseline"
          />
          <el-button
            data-d1="web-submit"
            :disabled="webSealState !== 'sealed' || webSubmittedOp !== null || webSubmitInFlight || webMatchedReceipt"
            @click="() => void submitWebPending()"
          >
            提交待核操作
          </el-button>
          <span data-d1="web-pending-unsent">{{ webPendingUnsent }}</span>
          <span data-d1="web-pending-lost">{{ webPendingLost }}</span>
          <el-button
            v-if="webSubmittedOp"
            data-d1="web-lookup"
            :disabled="webSubmitInFlight || webLookupInFlight"
            @click="() => void lookupWebLostAnswer()"
          >
            按原号查回
          </el-button>
          <el-button v-if="webRestoreOffered" data-d1="web-restore-draft" @click="restoreWebDraft">
            取回密封待核输入
          </el-button>
          <div v-if="webReceipt" class="d1-web-receipt" data-d1="web-receipt" :data-receipt-status="webReceipt.status">
            {{
              webReceipt.status === 'matched' ? `合成回执：v${webReceipt.result_version}（仅指纹；正文无服务备份，本页密封保留）`
              : webReceipt.status === 'unknown' ? '结果未知：保留原号与待核标志，未自动重发'
              : webReceipt.status === 'conflict' ? '编号冲突：同号异内容或异基准，未重发'
              : '未查到该号：不能证明未到达，保留原号待核（仅可查回，不重发）'
            }}
          </div>
          <p v-if="webRecoveryError" class="d1-web-recovery-error" data-d1="web-recovery-error">
            密封待核输入无法核验（存储读取失败、密钥不符或数据损坏）：原件保留，本页不显示、不覆盖。
          </p>
          <p v-if="webUnreadableRecords" class="d1-web-recovery-error" data-d1="web-unreadable-note">
            另有已暂存记录无法核验（密钥不符或数据损坏）：原件保留，不显示、不覆盖。
          </p>
          <p v-if="webRotationNote" class="d1-web-recovery-error" data-d1="web-rotation-note">
            换钥后的重新加密尚未完成：旧记录保持原样，将稍后重试。
          </p>
        </div>
      </template>
      <div class="d1-web-actions">
        <el-button data-d1="web-recheck" :disabled="webState === 'connecting'" @click="() => void recheckWebSession()">
          重新核对会话
        </el-button>
        <el-button data-d1="web-lock-page" :disabled="webState === 'connecting'" @click="lockWebPage">
          退出本页并锁定
        </el-button>
        <span class="d1-web-note" data-d1="web-capability-note">本机 API、文件选择与下载、更新、凭据、个人上传在此入口均不可用</span>
      </div>
    </section>
  </div>
</template>

<style>
body {
  margin: 0;
  background: var(--kgm-bg);
  color: var(--kgm-text);
  font-family: 'Segoe UI', 'Microsoft YaHei', sans-serif;
}
.d1-page {
  max-width: 2200px;
  margin: 0 auto;
  padding: 20px clamp(16px, 1.5vw, 32px) 64px;
}
.d1-shell {
  display: grid;
  grid-template-columns: 240px minmax(0, 1fr);
  gap: 20px;
  align-items: start;
  margin-top: 8px;
  min-width: 0;
}
.d1-left-rail {
  position: sticky;
  top: 12px;
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-width: 0;
  max-height: calc(100vh - 24px);
  padding-right: 2px;
  overflow-x: hidden;
  overflow-y: auto;
}
.d1-rail-group {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
}
.d1-rail-heading {
  padding: 0 4px;
  color: var(--kgm-muted);
  font-size: 0.75rem;
  font-weight: 600;
  letter-spacing: 0.04em;
}
.d1-content {
  min-width: 0;
}
@media (max-width: 900px) {
  .d1-shell {
    grid-template-columns: 200px minmax(0, 1fr);
    gap: 14px;
  }
}
@media (max-width: 640px) {
  .d1-page {
    padding: 12px 10px 48px;
  }
  .d1-shell {
    grid-template-columns: 168px minmax(0, 1fr);
    gap: 10px;
  }
}
.d1-theme-bar {
  display: flex;
  justify-content: flex-end;
  align-items: center;
  gap: 0.5rem;
  margin-bottom: 8px;
}
.centered {
  padding: 80px 0;
  text-align: center;
  color: var(--kgm-muted);
}
.muted {
  color: var(--kgm-muted);
  font-size: 0.85rem;
}
.maintenance-notice {
  margin-bottom: 12px;
  user-select: text;
}
.d1-rail-heading-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}
.d1-rail-current {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 4px;
  padding: 6px 4px 10px;
  border-bottom: 1px solid var(--kgm-line);
}
.d1-rail-current-label {
  color: var(--kgm-muted);
  font-size: 0.8rem;
}
.d1-rail-back {
  width: 100%;
  min-height: 42px;
  margin-left: 0;
  font-size: 0.95rem;
  font-weight: 600;
}
/* P2a explicit web runtime: limited synthetic identity workbench only. */
.d1-web-page { padding: 24px; }
.d1-web-panel { max-width: 720px; margin: 0 auto; display: flex; flex-direction: column; gap: 12px; }
.d1-web-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.d1-web-badge { font-size: 12px; padding: 2px 8px; border-radius: 10px; border: 1px solid currentColor; white-space: nowrap; }
.d1-web-identity { display: grid; grid-template-columns: repeat(auto-fill, minmax(160px, 1fr)); gap: 8px; margin: 0; }
.d1-web-identity dt { font-size: 12px; opacity: 0.7; }
.d1-web-identity dd { margin: 0; font-weight: 600; }
.d1-web-draft { width: 100%; font: inherit; padding: 8px; }
.d1-web-actions { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.d1-web-recovery { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 13px; }
.d1-web-seal-state { font-size: 12px; opacity: 0.9; }
.d1-web-op-label { font-size: 12px; opacity: 0.75; }
.d1-web-op-input { width: 90px; font: inherit; padding: 4px 6px; }
.d1-web-receipt { font-size: 13px; padding: 4px 8px; border-radius: 6px; border: 1px solid currentColor; }
.d1-web-recovery-error { font-size: 12px; margin: 0; color: var(--el-color-danger, #c45656); }
.d1-web-note { font-size: 12px; opacity: 0.75; }
.d1-web-loss-note { font-size: 12px; margin: 0; padding: 6px 8px; border: 1px solid currentColor; border-radius: 6px; }
</style>
