<script setup lang="ts">
/**
 * D1 application shell: host bootstrap, context load, view routing, the
 * unified leave coordinator and the close handshake (spec §11.3).
 *
 * The session token lives in the client module only. All leave actions
 * (close / switch date / switch term / back to calendar / settings) go
 * through one coordinator; a failed or conflicted save keeps the page.
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { apiGet, ApiError, apiPatch, setSessionToken } from './client'
import { createTodoStore } from './todos'
import { createTodoSyncRunner } from './todoSyncRunner'
import { createTodoSyncStore, rememberWorkbenchSyncStatus } from './todoSync'
import { desktopPreferences } from './desktopPreferences'
import { createEditorAutoSave } from './editorAutoSave'
import {
  BRIDGE_PROTOCOL,
  completeCloseWithFallback,
  confirmCurrentCloseRequest,
  createBackupRestoreHost,
  hostGlobal,
  isBootstrapApiReady,
  registerPageHandlers,
  waitForApi,
  type CloseAuthority,
  type HostApi,
} from './bridge'
import {
  LeaveCoordinator,
  type BlockingDraft,
  type SettingsDraftTarget,
  type SettingsDraftTargetKind,
  type LeaveEditor,
  type SaveOutcome,
} from './leave'
import { effectiveInstallFailure, isUpdateBusy, type UpdateChannel, type UpdateStatus } from './update'
import {
  createBackupWorkbenchController,
  WORKBENCH_STATUS_REFRESH_MS,
  WORKBENCH_UNSAVED_RECHECK_MS,
  type BackupWorkbenchState,
} from './backupWorkbench'
import type { MaintenanceOperationRef } from './backupMaintenance'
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
const bootState = ref<
  | 'connecting'
  | 'uninitialized'
  | 'ready'
  | 'error'
  | 'recovering'
  | 'recovery_blocked'
>('connecting')
const bootError = ref('')
/** The one host instance captured by this page realm; never a later global. */
const pageHost = ref<HostApi | null>(null)
const context = ref<LocalContext | null>(null)
type RecoveryBlockKind = 'context' | 'installed'
const recoveryState = ref<'idle' | 'reloading' | 'blocked'>('idle')
const recoveryBlockKind = ref<RecoveryBlockKind | null>(null)
const recoveryBlockCode = ref('')
const recoveryPending = ref(false)
const recoveryError = ref('')
const recoveryAttempt = ref(0)
let contextReloadSeq = 0
let lastRecoveryKey = ''
let recoveryCompleted = false
let recoveryInFlight: Promise<void> | null = null
let recoveryDisposed = false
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
  if (
    bootState.value === 'connecting' ||
    bootState.value === 'error' ||
    bootState.value === 'recovering' ||
    bootState.value === 'recovery_blocked'
  ) {
    return ''
  }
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
const workbenchState = ref<BackupWorkbenchState>({
  view: null,
  loading: false,
  readFailed: false,
  busyAction: null,
  actionNotice: '',
  actionError: '',
  unsavedInput: false,
  pageReady: false,
})
const actualUnsavedInput = ref(false)
const workbenchController = createBackupWorkbenchController({
  host: {
    getBackupWorkbenchStatus: () =>
      maintenanceHost.getBackupWorkbenchStatus?.() ??
      Promise.resolve({
        available: false,
        main_status: 'unavailable',
        error: { code: 'HOST_CORE_UNAVAILABLE' },
      }),
    setBackupWorkbenchUnsavedInput: (input) =>
      maintenanceHost.setBackupWorkbenchUnsavedInput?.(input) ??
      Promise.resolve({ ok: false, error: { code: 'BRIDGE_NOT_READY' } }),
    startBackupWorkbenchCheck: () =>
      maintenanceHost.startBackupWorkbenchCheck?.() ??
      Promise.resolve({ ok: false, error: { code: 'BRIDGE_NOT_READY' } }),
    confirmBackupWorkbenchTargetConsent: (input) =>
      maintenanceHost.confirmBackupWorkbenchTargetConsent?.(input) ??
      Promise.resolve({ ok: false, error: { code: 'WORKBENCH_CONFIRMATION_INVALID' } }),
    confirmBackupWorkbenchEmptyTargetRoot: (input) =>
      maintenanceHost.confirmBackupWorkbenchEmptyTargetRoot?.(input) ??
      Promise.resolve({ ok: false, error: { code: 'WORKBENCH_CONFIRMATION_INVALID' } }),
    verifyBackupWorkbenchRemote: (input) =>
      maintenanceHost.verifyBackupWorkbenchRemote?.(input) ??
      Promise.resolve({ ok: false, error: { code: 'BRIDGE_NOT_READY' } }),
    startBackupWorkbenchContinuation: (input) =>
      maintenanceHost.startBackupWorkbenchContinuation?.(input) ??
      Promise.resolve({ ok: false, error: { code: 'BRIDGE_NOT_READY' } }),
  },
  onChange: (next) => {
    workbenchState.value = next
  },
})
let workbenchPollTimer: ReturnType<typeof setInterval> | null = null
let unsavedPollTimer: ReturnType<typeof setInterval> | null = null
let unsavedRecheckTimer: ReturnType<typeof setTimeout> | null = null
let pageGeneration = 1
const UNSAVED_DOCUMENT_EVENTS = [
  'input',
  'change',
  'compositionend',
  'focusout',
  'keyup',
] as const
const maintenanceOpen = ref(false)
const continuationRef = ref<MaintenanceOperationRef | null>(null)
const setupReplayOpen = ref(false)
const setupReplayBusy = ref(false)
/** Display-only restore completion/protection text from the new host. */
const maintenanceNotice = ref('')
const maintenanceBusy = ref(false)
const maintenanceBlocking = ref(false)
const maintenanceLocked = computed(
  () => maintenanceBusy.value || maintenanceBlocking.value,
)
const pageFrozen = computed(
  () =>
    closeLocked.value ||
    closeFinalAllowed.value ||
    maintenanceLocked.value ||
    recoveryState.value !== 'idle',
)
const recoveryBlockTitle = computed(() => {
  if (recoveryBlockKind.value === 'installed') {
    return recoveryPending.value
      ? '资料已安装，接续状态待核对'
      : '资料已安装，重新打开失败'
  }
  return '恢复后读取资料失败'
})
const maintenanceMode = computed<'setup' | 'settings'>(() =>
  bootState.value === 'uninitialized' ? 'setup' : 'settings',
)
/** Settings mirrors the visible backup section so the panel stays short. */
const backupPanelView = ref<
  'webdav-backup' | 'local-backup' | 'local-restore' | 'webdav-restore' | 'schedule'
>('webdav-backup')
const workbenchView = computed(() => workbenchState.value.view)
const workbenchLoading = computed(() => workbenchState.value.loading)
const workbenchReadFailed = computed(() => workbenchState.value.readFailed)
const workbenchBusyAction = computed(() => workbenchState.value.busyAction)
const workbenchNotice = computed(() => workbenchState.value.actionNotice)
const workbenchError = computed(() => workbenchState.value.actionError)
const workbenchUnsavedInput = computed(() => actualUnsavedInput.value)
const currentArchiveLabel = computed(() => {
  const current = context.value
  if (!current) return ''
  const parts: string[] = []
  if (current.profile?.display_name) parts.push(current.profile.display_name)
  if (current.class?.name) parts.push(current.class.name)
  return parts.join(' · ')
})
/** Page-level auto-save and optional Nextcloud todo sync runners. */
let todoSyncRunnerStore = createTodoSyncStore()
let nextcloudRunnerEpoch = 0
const todoStore = shallowRef(createTodoStore())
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
  () =>
    bootState.value === 'connecting' ||
    bootState.value === 'error' ||
    bootState.value === 'recovering' ||
    bootState.value === 'recovery_blocked',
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
const workbenchBusy = computed(() => todoStore.value.busy.value)
const pageBusy = computed(
  () =>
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
  const bridge = hostGlobal()?.api?.set_page_busy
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
  const bridge = hostGlobal()?.api?.set_page_busy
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
  if (recoveryState.value !== 'idle') return null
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
  if (
    closeLocked.value ||
    pageBusy.value ||
    maintenanceLocked.value ||
    recoveryState.value !== 'idle'
  ) {
    return
  }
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
    refreshUnsavedInput()
    return
  }
  if (view.value.name === 'editor') {
    registerEditorFor(
      `daily:${view.value.planDate}:${view.value.planId ?? ''}`,
      bridge,
    )
    refreshUnsavedInput()
    return
  }
  if (view.value.name === 'weekly-editor') {
    registerWeeklyEditor(bridge)
    refreshUnsavedInput()
    return
  }
  if (bridge) {
    editorBridge = bridge
    editorBridgeOwner = null
  }
  refreshUnsavedInput()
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

/** Stale SetupView initialisation must not overwrite recovery/new identity. */
function onSetupInitialized(next: LocalContext): void {
  if (
    recoveryState.value !== 'idle' ||
    bootState.value !== 'uninitialized'
  ) {
    return
  }
  updateContext(next)
}

/**
 * Start the optional Nextcloud background todo sync exactly once, and only when
 * the component is installed.  A deselected component leaves no timer and no
 * status probe running; local todos work normally without it.
 */
function startNextcloudRunnerIfInstalled(): void {
  if (!nextcloudInstalled.value || todoSyncRunner !== null) return
  const runnerEpoch = nextcloudRunnerEpoch
  const runnerStore = todoSyncRunnerStore
  const runnerTodoStore = todoStore.value
  todoSyncRunner = createTodoSyncRunner({
    store: runnerStore,
    intervalMinutes: () => desktopPreferences.state.todoSyncMinutes,
    onSynced: async () => {
      if (runnerEpoch !== nextcloudRunnerEpoch) return
      if (runnerStore.state.status) {
        rememberWorkbenchSyncStatus(runnerStore.state.status)
      }
      if (runnerEpoch !== nextcloudRunnerEpoch) return
      const profileId = context.value?.profile?.id
      if (profileId) await runnerTodoStore.load(profileId)
    },
  })
  todoSyncRunner.start()
}

function stopNextcloudRunnerForRecovery(): void {
  nextcloudRunnerEpoch += 1
  todoSyncRunner?.stop()
  todoSyncRunner = null
  todoSyncRunnerStore.resetLocal()
  todoSyncRunnerStore.state.status = null
  todoSyncRunnerStore = createTodoSyncStore()
  rememberWorkbenchSyncStatus(null)
}

interface OptionalComponentsPayload {
  components?: Array<{ component?: string; installed?: boolean }>
  nextcloud_installed?: boolean
}

async function readOptionalComponents(): Promise<OptionalComponentsPayload | null> {
  try {
    return await apiGet<OptionalComponentsPayload>('/api/local/components')
  } catch {
    // A missing/failed probe keeps the component hidden; it never invents use.
    return null
  }
}

function applyOptionalComponents(payload: OptionalComponentsPayload | null): void {
  const installed = payload?.nextcloud_installed === true
  nextcloudInstalled.value = installed
  if (!installed) stopNextcloudRunnerForRecovery()
  else startNextcloudRunnerIfInstalled()
}

async function reloadContext(): Promise<LocalContext> {
  // Ordinary reload/old settings callbacks must not allocate a new token or
  // overwrite recovering/recovery-blocked identity; bootstrap stays idle.
  if (
    recoveryState.value !== 'idle' ||
    recoveryDisposed ||
    bootState.value === 'recovering' ||
    bootState.value === 'recovery_blocked'
  ) {
    throw new Error('RECOVERY_IN_PROGRESS')
  }
  const seq = ++contextReloadSeq
  const next = await apiGet<LocalContext>('/api/local/context')
  if (seq !== contextReloadSeq) return next
  const components = await readOptionalComponents()
  if (seq !== contextReloadSeq) return next
  applyOptionalComponents(components)
  updateContext(next)
  return next
}

/**
 * Immediately detach the old profile's UI/draft/write/status handles before any
 * post-restore read.  Keeping this synchronous is what makes slow/failed
 * recovery reads unable to fall back to an old-ready parent.
 */
function prepareRecoveryIsolation(): void {
  contextReloadSeq += 1
  recoveryAttempt.value += 1
  view.value = { name: 'workbench', panel: 'home' }
  todoStore.value = createTodoStore()
  desktopPreferences.clear()
  continuationRef.value = null
  for (const target of [
    weeklyEditorRef.value,
    listeningEditorRef.value,
    listeningListRef.value,
    curriculumEditorRef.value,
  ]) {
    try {
      target?.resetForContext()
    } catch {
      // An old editor reset failure must not keep the old identity ready.
    }
  }
  clearWeeklyState()
  clearListeningState()
  clearCurriculumState()
  editorBridge = null
  editorBridgeOwner = null
  observationsBusy.value = false
  editorBusy.value = false
  weeklyListBusy.value = false
  weeklyCreatePreset.value = null
  settingsDraftActive.value = false
  settingsDraftTargets.value = []
  blockedDraftNotice.value = null
  resetTheme('restore')
  setupReplayOpen.value = false
  setupReplayBusy.value = false
  maintenanceOpen.value = false
  maintenanceNotice.value = ''
  maintenanceBusy.value = false
  maintenanceBlocking.value = false
  actualUnsavedInput.value = false
  nextcloudInstalled.value = false
  stopNextcloudRunnerForRecovery()
  workbenchController.clearStatus()
  workbenchController.holdRefresh(true)
  context.value = null
  recoveryError.value = ''
  recoveryBlockKind.value = null
  recoveryBlockCode.value = ''
}

async function runRecoveryReload(pending: boolean): Promise<void> {
  const attempt = ++recoveryAttempt.value
  const token = ++contextReloadSeq
  const current = () =>
    !recoveryDisposed &&
    recoveryState.value === 'reloading' &&
    recoveryAttempt.value === attempt &&
    contextReloadSeq === token
  try {
    const next = await apiGet<LocalContext>('/api/local/context')
    if (!current()) return
    const components = await readOptionalComponents()
    if (!current()) return
    if (next.status === 'ready' && next.profile?.id) {
      await desktopPreferences.load(next.profile.id, true)
      if (!current()) return
    } else {
      desktopPreferences.clear()
      if (!current()) return
    }
    if (pageTicket) {
      await workbenchController.refresh({ force: true })
      if (!current()) return
    }
    const installed = components?.nextcloud_installed === true
    nextcloudInstalled.value = installed
    updateContext(next)
    recoveryState.value = 'idle'
    recoveryBlockKind.value = null
    recoveryBlockCode.value = ''
    recoveryError.value = ''
    recoveryPending.value = pending === true
    recoveryCompleted = true
    workbenchController.holdRefresh(false)
    refreshUnsavedInput()
    maintenanceOpen.value = false
    if (pending) {
      maintenanceNotice.value = '已恢复，接续状态待核对'
      ElMessage.warning('已恢复，接续状态待核对')
    } else {
      maintenanceNotice.value = '已从所选版本恢复'
      ElMessage.success('已从所选版本恢复')
    }
    if (installed) startNextcloudRunnerIfInstalled()
  } catch (err) {
    if (!current()) return
    recoveryState.value = 'blocked'
    recoveryBlockKind.value = 'context'
    recoveryBlockCode.value = ''
    bootState.value = 'recovery_blocked'
    context.value = null
    recoveryError.value =
      '恢复后读取资料失败。已安装的资料与恢复前保护副本保留；请重试读取，或安全关闭应用后重新打开。不会再次安装或上传备份。'
    maintenanceNotice.value = ''
    workbenchController.clearStatus()
    workbenchController.holdRefresh(true)
    ElMessage.error(`恢复后读取资料失败：${String(err)}`)
  }
}

function startRecoveryReload(pending: boolean): Promise<void> {
  if (recoveryInFlight) return recoveryInFlight
  let wrapped: Promise<void>
  wrapped = runRecoveryReload(pending).finally(() => {
    if (recoveryInFlight === wrapped) recoveryInFlight = null
  })
  recoveryInFlight = wrapped
  return wrapped
}

async function onMaintenanceRecovered(
  pending: boolean = false,
  operationKey: string = '',
): Promise<void> {
  if (recoveryInFlight) return recoveryInFlight
  if (recoveryState.value !== 'idle') return
  if (
    operationKey &&
    operationKey === lastRecoveryKey &&
    bootState.value === 'ready'
  ) {
    return
  }
  if (!operationKey && recoveryCompleted) return
  if (operationKey) lastRecoveryKey = operationKey
  recoveryCompleted = false
  prepareRecoveryIsolation()
  recoveryPending.value = pending === true
  recoveryState.value = 'reloading'
  bootState.value = 'recovering'
  await startRecoveryReload(pending === true)
}

function onMaintenanceRecoveryBlocked(
  pending: boolean = false,
  code: string = 'REOPEN_FAILED',
  operationKey: string = '',
): void {
  if (
    recoveryState.value === 'blocked' &&
    recoveryBlockKind.value === 'installed' &&
    operationKey &&
    operationKey === lastRecoveryKey
  ) {
    return
  }
  if (
    operationKey &&
    operationKey === lastRecoveryKey &&
    recoveryState.value === 'idle' &&
    bootState.value === 'ready'
  ) {
    return
  }
  if (operationKey) lastRecoveryKey = operationKey
  recoveryCompleted = false
  prepareRecoveryIsolation()
  recoveryPending.value = pending === true
  recoveryBlockKind.value = 'installed'
  recoveryBlockCode.value = code
  recoveryState.value = 'blocked'
  bootState.value = 'recovery_blocked'
  recoveryError.value = pending
    ? '资料已安装但接续状态待核对；请安全重启应用后核对当前档案。不会再次安装或上传，也不会提前进入工作台。'
    : '资料已安装但重新打开失败；请安全重启应用后核对当前档案。不会再次安装或上传，也不会提前进入工作台。'
  maintenanceNotice.value = ''
  ElMessage.warning(recoveryError.value)
}

async function retryRecoveryContext(): Promise<void> {
  if (
    recoveryState.value !== 'blocked' ||
    recoveryBlockKind.value !== 'context' ||
    closeLocked.value ||
    closeFinalAllowed.value
  ) {
    return
  }
  if (recoveryInFlight) return recoveryInFlight
  recoveryBlockKind.value = null
  recoveryBlockCode.value = ''
  recoveryError.value = ''
  recoveryState.value = 'reloading'
  bootState.value = 'recovering'
  await startRecoveryReload(recoveryPending.value === true)
}

function disposeRecovery(): void {
  recoveryDisposed = true
  recoveryAttempt.value += 1
  contextReloadSeq += 1
  recoveryInFlight = null
}

function onMaintenanceCompleted(completion: {
  kind: string
  target?: 'local' | 'webdav' | 'nextcloud'
}): void {
  if (completion.kind === 'backup') {
    ElMessage.success(
      completion.target === 'webdav'
        ? 'WebDAV 备份操作已结束，请在备份状态中核对结果'
        : completion.target === 'nextcloud'
          ? 'Nextcloud 备份操作已结束，请在备份状态中核对结果'
          : '完整本地备份已创建',
    )
    void workbenchController.refresh({ force: true })
  }
}

/** Open the panel only from a stable page: an unconfirmed draft blocks it. */
function openMaintenance(): void {
  if (maintenanceLocked.value || recoveryState.value !== 'idle') return
  const draft = currentBlockingDraft()
  if (draft) {
    notifyBlockedDraft(draft)
    ElMessage.warning(draft.message)
    return
  }
  maintenanceOpen.value = true
}

// -- WD4 workbench status / unsaved-input synchronization -------------------
function computeActualUnsavedInput(): boolean {
  try {
    if (editorBridge?.isDirty?.() === true) return true
    return currentBlockingDraft() !== null
  } catch {
    return true
  }
}

function refreshUnsavedInput(): void {
  if (
    closeLocked.value ||
    closeFinalAllowed.value ||
    recoveryState.value !== 'idle'
  ) {
    return
  }
  const next = computeActualUnsavedInput()
  actualUnsavedInput.value = next
  workbenchController.setUnsavedInput(next)
}

function scheduleUnsavedRecheck(): void {
  if (closeLocked.value || closeFinalAllowed.value) return
  if (unsavedRecheckTimer !== null) return
  unsavedRecheckTimer = setTimeout(() => {
    unsavedRecheckTimer = null
    if (closeLocked.value || closeFinalAllowed.value) return
    refreshUnsavedInput()
  }, 50)
}

function onUnsavedDocumentEvent(): void {
  scheduleUnsavedRecheck()
}

function onWindowFocusUnsaved(): void {
  scheduleUnsavedRecheck()
}

function stopWorkbenchTimers(): void {
  if (workbenchPollTimer !== null) {
    clearInterval(workbenchPollTimer)
    workbenchPollTimer = null
  }
  if (unsavedPollTimer !== null) {
    clearInterval(unsavedPollTimer)
    unsavedPollTimer = null
  }
  if (unsavedRecheckTimer !== null) {
    clearTimeout(unsavedRecheckTimer)
    unsavedRecheckTimer = null
  }
}

function startWorkbenchTimers(): void {
  if (typeof document === 'undefined' || !document.body) return
  if (workbenchPollTimer === null) {
    workbenchPollTimer = setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return
      if (
        closeLocked.value ||
        closeFinalAllowed.value ||
        recoveryState.value !== 'idle'
      ) {
        return
      }
      void workbenchController.refresh()
    }, WORKBENCH_STATUS_REFRESH_MS)
  }
  if (unsavedPollTimer === null) {
    unsavedPollTimer = setInterval(() => {
      if (closeLocked.value || closeFinalAllowed.value) return
      refreshUnsavedInput()
    }, WORKBENCH_UNSAVED_RECHECK_MS)
  }
}

function bindWorkbenchPage(): void {
  workbenchController.setPage(pageTicket, pageGeneration)
  if (pageTicket) void workbenchController.refresh()
  refreshUnsavedInput()
}

function handleWorkbenchRefresh(): void {
  if (
    closeLocked.value ||
    closeFinalAllowed.value ||
    recoveryState.value !== 'idle'
  ) {
    return
  }
  void workbenchController.refresh({ force: true })
}

function handleWorkbenchInvalidated(): void {
  if (recoveryState.value !== 'idle') return
  workbenchController.clearStatus()
}

function handleWorkbenchCheck(): void {
  if (
    closeLocked.value ||
    closeFinalAllowed.value ||
    recoveryState.value !== 'idle'
  ) {
    return
  }
  void workbenchController.startCheck()
}

function handleWorkbenchConsent(binding: string): void {
  if (
    closeLocked.value ||
    closeFinalAllowed.value ||
    recoveryState.value !== 'idle'
  ) {
    return
  }
  void workbenchController.confirmConsent(binding)
}

function handleWorkbenchEmptyRoot(binding: string): void {
  if (
    closeLocked.value ||
    closeFinalAllowed.value ||
    recoveryState.value !== 'idle'
  ) {
    return
  }
  void workbenchController.confirmEmptyRoot(binding)
}

function handleWorkbenchVerifyRemote(
  binding: string,
  password: string | null,
): void {
  if (
    closeLocked.value ||
    closeFinalAllowed.value ||
    recoveryState.value !== 'idle'
  ) {
    return
  }
  void workbenchController.verifyRemote(binding, password)
}

async function handleWorkbenchContinueWork(binding: string): Promise<void> {
  if (
    closeLocked.value ||
    closeFinalAllowed.value ||
    maintenanceBusy.value ||
    recoveryState.value !== 'idle'
  ) {
    return
  }
  const draft = currentBlockingDraft()
  if (draft) {
    notifyBlockedDraft(draft)
    ElMessage.warning(draft.message)
    return
  }
  const result = await workbenchController.continueWork(binding)
  if (!result.ok || !result.ref) return
  continuationRef.value = result.ref
  if (view.value.name === 'settings') {
    // The embedded backup panel inside Settings consumes the prop directly.
    return
  }
  if (!maintenanceOpen.value) {
    maintenanceOpen.value = true
  }
}

function onMaintenanceOpen(value: boolean): void {
  maintenanceOpen.value = value
  if (!value) continuationRef.value = null
}

function handleWorkbenchHoldRefresh(held: boolean): void {
  if (recoveryState.value !== 'idle') return
  workbenchController.holdRefresh(held === true)
}

function handleWorkbenchManualBackup(): void {
  openWorkbenchMaintenance()
}

function handleWorkbenchOpenDetail(): void {
  openWorkbenchMaintenance()
}

function handleWorkbenchOpenSettings(): void {
  if (
    maintenanceLocked.value ||
    closeLocked.value ||
    closeFinalAllowed.value
  ) {
    return
  }
  if (view.value.name === 'settings') {
    // Embedded backup panel: switch its visible section instead of opening a
    // second maintenance dialog inside the already-open panel.
    backupPanelView.value = 'webdav-backup'
    return
  }
  if (maintenanceOpen.value) return
  openWorkbenchMaintenance()
}

function openWorkbenchMaintenance(): void {
  if (
    maintenanceLocked.value ||
    closeLocked.value ||
    closeFinalAllowed.value ||
    recoveryState.value !== 'idle'
  ) {
    return
  }
  // Never stack a second maintenance dialog on top of the open one.
  if (maintenanceOpen.value) return
  const draft = currentBlockingDraft()
  if (draft) {
    notifyBlockedDraft(draft)
    ElMessage.warning(draft.message)
    return
  }
  void leaveForAction('calendar', () => {
    maintenanceOpen.value = true
    return 'left'
  })
}

watch(
  () => [
    settingsDraftActive.value,
    settingsDraftTargets.value,
    observationsBusy.value,
    weeklyListBusy.value,
    weeklyEditorBusy.value,
    listeningListBusy.value,
    listeningEditorBusy.value,
    curriculumEditorBusy.value,
  ] as const,
  () => scheduleUnsavedRecheck(),
  { deep: true },
)
watch(
  () => view.value,
  () => {
    scheduleUnsavedRecheck()
  },
  { deep: true },
)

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
  if (action.kind !== 'close' && recoveryState.value !== 'idle') {
    ElMessage.warning('恢复后资料正在重新读取或待核对，请先处理当前恢复状态')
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
        await hostGlobal()?.api?.complete_close?.({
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
      completeClose: (payload) => hostGlobal()?.api?.complete_close?.(payload) ?? Promise.resolve({}),
      queryCloseState: (payload) => hostGlobal()?.api?.get_close_state?.(payload) ?? Promise.resolve({}),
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
        hostGlobal()?.api?.get_close_state?.(payload) ?? Promise.resolve({}),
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
        void hostGlobal()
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
      await hostGlobal()?.api?.complete_close?.({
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
    const next = await hostGlobal()?.api?.get_update_state?.()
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
    const next = await hostGlobal()?.api?.check_for_update?.()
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
      const raw = await hostGlobal()?.api?.get_update_state?.()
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
    const next = await hostGlobal()?.api?.start_update_download?.()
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
    const next = await hostGlobal()?.api?.cancel_update_download?.()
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
    const next = await hostGlobal()?.api?.set_update_channel?.(channel)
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
      actual = await hostGlobal()?.api?.get_update_state?.()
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
    const result = await hostGlobal()?.api?.install_update?.()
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


async function bootstrap(): Promise<void> {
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
  const ready = await waitForApi(() => isBootstrapApiReady(hostGlobal()))
  const host = hostGlobal()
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
    if (bootstrapInfo.launch_token) {
      setSessionToken(bootstrapInfo.launch_token)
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
    pageGeneration =
      typeof bootstrapInfo.document_generation === 'number' &&
      Number.isSafeInteger(bootstrapInfo.document_generation)
        ? bootstrapInfo.document_generation
        : 1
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
    bindWorkbenchPage()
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
  disposeRecovery()
  if (typeof window !== 'undefined' && typeof window.removeEventListener === 'function') {
    window.removeEventListener('keydown', onShortcutKeydown, true)
    window.removeEventListener('focus', onWindowFocusUnsaved)
  }
  if (typeof document !== 'undefined' && typeof document.removeEventListener === 'function') {
    for (const eventName of UNSAVED_DOCUMENT_EVENTS) {
      document.removeEventListener(eventName, onUnsavedDocumentEvent, true)
    }
  }
  stopWorkbenchTimers()
  workbenchController.clearPage()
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
    void hostGlobal()?.api?.set_page_busy?.({
      busy: false,
      seq: ++pageBusySeq,
      page_ticket: pageTicket,
    })
  }
})

onMounted(() => {
  if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    window.addEventListener('keydown', onShortcutKeydown, true)
    window.addEventListener('focus', onWindowFocusUnsaved)
  }
  if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
    for (const eventName of UNSAVED_DOCUMENT_EVENTS) {
      document.addEventListener(eventName, onUnsavedDocumentEvent, true)
    }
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
        || recoveryState.value !== 'idle'
        || currentBlockingDraft() !== null,
    })
    autoSaveRunner.start()
    startWorkbenchTimers()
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
    workbench: () => workbenchState.value,
    unsavedInput: () => actualUnsavedInput.value,
    refreshUnsavedInput,
    recovery: () => ({
      state: recoveryState.value,
      kind: recoveryBlockKind.value,
      code: recoveryBlockCode.value,
      pending: recoveryPending.value,
      error: recoveryError.value,
      contextProfileId: context.value?.profile?.id ?? null,
    }),
    retryRecoveryContext: () => void retryRecoveryContext(),
  }
  ;(window as unknown as { __d1AppCloseChoice?: object }).__d1AppCloseChoice = {
    visible: () => closeChoiceVisible.value,
    resolve: (choice: 'keep_waiting' | 'stop_and_exit') => resolveCloseTaskChoice(choice),
  }
  void bootstrap()
})
</script>

<template>
  <div class="d1-page">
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
      v-if="
        maintenanceNotice &&
        bootState !== 'connecting' &&
        bootState !== 'error' &&
        bootState !== 'recovering' &&
        bootState !== 'recovery_blocked'
      "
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
    <div
      v-else-if="bootState === 'recovering'"
      class="centered"
      data-d1="recovery-loading"
    >
      正在读取恢复后的资料…
    </div>
    <el-result
      v-else-if="bootState === 'recovery_blocked'"
      icon="warning"
      :title="recoveryBlockTitle"
      :sub-title="recoveryError"
      data-d1="recovery-blocked"
      :data-recovery-kind="recoveryBlockKind ?? ''"
    >
      <template #extra>
        <el-button
          v-if="recoveryBlockKind === 'context'"
          type="primary"
          class="kgm-primary-action"
          :disabled="closeLocked || closeFinalAllowed"
          data-d1="recovery-retry"
          @click="() => void retryRecoveryContext()"
        >
          重试读取
        </el-button>
        <p class="muted" data-d1="recovery-exit-hint">
          资料与恢复前保护副本已保留；不会再次安装或上传备份。可安全关闭本窗口后重新打开应用核对当前档案。
        </p>
      </template>
    </el-result>
    <SetupView
      v-else-if="bootState === 'uninitialized'"
      :context="context"
      :setup-services-seen="setupServicesSeen"
      :nextcloud-installed="nextcloudInstalled"
      @initialized="onSetupInitialized"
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
        :frozen="pageFrozen"
        :todo-store="todoStore"
        :workbench-view="workbenchView"
        :workbench-loading="workbenchLoading"
        :workbench-read-failed="workbenchReadFailed"
        :workbench-unsaved-input="workbenchUnsavedInput"
        :workbench-busy-action="workbenchBusyAction"
        :workbench-notice="workbenchNotice"
        :workbench-error="workbenchError"
        @workbench-refresh="handleWorkbenchRefresh"
        @workbench-check="handleWorkbenchCheck"
        @workbench-consent="handleWorkbenchConsent"
        @workbench-empty-root="handleWorkbenchEmptyRoot"
        @workbench-verify-remote="handleWorkbenchVerifyRemote"
        @workbench-continue-work="handleWorkbenchContinueWork"
        @workbench-manual-backup="handleWorkbenchManualBackup"
        @workbench-open-settings="handleWorkbenchOpenSettings"
        @workbench-open-detail="handleWorkbenchOpenDetail"
        @workbench-hold-refresh="handleWorkbenchHoldRefresh"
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
        :frozen="pageFrozen"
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
        :frozen="pageFrozen"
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
        :frozen="pageFrozen"
        :disabled="pageFrozen"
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
        :frozen="pageFrozen"
        :disabled="pageFrozen"
        :profile-epoch="profileEpoch"
        :navigation-target="PAGE_NAVIGATION_TARGET"
        @register-editor="registerListeningEditor"
        @busy="onListeningEditorBusy"
        @back="() => void backFromListeningEditor()"
        @open-settings="() => void openSettingsFromListening()"
      />
      <CurriculumPlansView
        v-else-if="view.name === 'curriculum-plans'"
        :frozen="pageFrozen"
        :disabled="pageFrozen"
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
        :frozen="pageFrozen"
        :disabled="pageFrozen"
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
          :disabled="pageFrozen"
          @click="() => void leaveForAction('calendar', goWorkbench)"
        >
          返回工作台
        </el-button>
        <WeeklyPlansView
          :disabled="pageFrozen"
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
        :disabled="pageFrozen"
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
        :frozen="pageFrozen"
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
        :frozen="pageFrozen"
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
            :show-workbench-status="true"
            :workbench-view="workbenchView"
            :workbench-loading="workbenchLoading"
            :workbench-read-failed="workbenchReadFailed"
            :workbench-unsaved-input="workbenchUnsavedInput"
            :workbench-busy-action="workbenchBusyAction"
            :workbench-notice="workbenchNotice"
            :workbench-error="workbenchError"
            :initial-operation-ref="continuationRef"
            :current-archive-label="currentArchiveLabel"
            @workbench-refresh="handleWorkbenchRefresh"
            @workbench-invalidated="handleWorkbenchInvalidated"
            @workbench-check="handleWorkbenchCheck"
            @workbench-consent="handleWorkbenchConsent"
            @workbench-empty-root="handleWorkbenchEmptyRoot"
            @workbench-verify-remote="handleWorkbenchVerifyRemote"
            @workbench-continue-work="handleWorkbenchContinueWork"
            @workbench-open-settings="handleWorkbenchOpenSettings"
            @workbench-hold-refresh="handleWorkbenchHoldRefresh"
            @continuation-consumed="continuationRef = null"
            @update:open="onMaintenanceOpen"
            @busy="maintenanceBusy = $event"
            @blocking="maintenanceBlocking = $event"
            @recovered="onMaintenanceRecovered"
            @recovery-blocked="onMaintenanceRecoveryBlocked"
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

    <!-- Standalone dialog uses the same workbench controller for setup and
         explicit workbench entry; Settings embeds the same panel above. -->
    <BackupRestorePanel
      v-if="maintenanceOpen"
      :open="maintenanceOpen"
      :mode="maintenanceMode"
      :host="maintenanceHost"
      :frozen="closeLocked"
      :show-workbench-status="maintenanceMode === 'settings'"
      :workbench-view="workbenchView"
      :workbench-loading="workbenchLoading"
      :workbench-read-failed="workbenchReadFailed"
      :workbench-unsaved-input="workbenchUnsavedInput"
      :workbench-busy-action="workbenchBusyAction"
      :workbench-notice="workbenchNotice"
      :workbench-error="workbenchError"
      :initial-operation-ref="continuationRef"
      :current-archive-label="currentArchiveLabel"
      @workbench-refresh="handleWorkbenchRefresh"
      @workbench-invalidated="handleWorkbenchInvalidated"
      @workbench-check="handleWorkbenchCheck"
      @workbench-consent="handleWorkbenchConsent"
      @workbench-empty-root="handleWorkbenchEmptyRoot"
      @workbench-verify-remote="handleWorkbenchVerifyRemote"
      @workbench-continue-work="handleWorkbenchContinueWork"
      @workbench-open-settings="handleWorkbenchOpenSettings"
      @workbench-hold-refresh="handleWorkbenchHoldRefresh"
      @continuation-consumed="continuationRef = null"
      @update:open="onMaintenanceOpen"
      @busy="maintenanceBusy = $event"
      @blocking="maintenanceBlocking = $event"
      @recovered="onMaintenanceRecovered"
      @recovery-blocked="onMaintenanceRecoveryBlocked"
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
</style>
