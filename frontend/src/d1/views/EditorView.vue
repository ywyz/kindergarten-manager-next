<script setup lang="ts">
/**
 * Real daily-plan editor (D1 spec §11.1/§11.2).
 *
 * 2026-11-22 desktop-feedback layout: the default view is one continuous,
 * fully readable 一日活动计划 document — every actual column (raw lesson
 * plan, morning games with every group's every subfield, morning talk,
 * collective activity incl. the stored split baseline, post-group games,
 * afternoon outdoor, reflection with implementation material) stays mounted
 * and visible at once, so old data, long text and empty drafts read without
 * tab switching. Operations are no longer repeated inside the preview: the
 * rail keeps the main actions in order (拆分教案并修改 — shown as 填入原教案
 * while the raw lesson is empty / 生成其他活动内容 / 生成一日活动反思 /
 * 修改指定内容 / 保存 / 导出 Word) plus the auxiliary entries (任务 for the
 * AI tasks + version history, back to the workbench, settings).
 *
 * Editing still goes through the explicit column dialog with an independent
 * copy. Confirm only fills the live draft (never saves a business version);
 * cancel keeps the previous draft byte-equivalent. The dialog is pinned to
 * its opening plan/version/section/session and joins leave/close and AI-write
 * protection.
 *
 * State: loading / ready / saving / conflict / save_failed plus the initial
 * create_confirmation. The dirty baseline is the server-normalized saveable
 * value; manual save and leave save share one saveCurrent with a single
 * in-flight request. Input composition keeps receiving the final events
 * before the form is locked; late input is defended with an edit epoch and
 * temporary-key identity backfill; 409 keeps the draft and offers explicit
 * discard / resubmit-after-comparison.
 */
import {
  computed,
  nextTick,
  onBeforeUnmount,
  onMounted,
  ref,
  watch,
} from 'vue'
import { ElMessage } from 'element-plus'
import {
  apiGet,
  apiPatch,
  apiPost,
  apiPostWithStatus,
  ApiError,
  getSessionEpoch,
  pathSegment,
} from '../client'
import { queryAiReceipt, receiptMessage, isIndeterminate } from '../operations'
import {
  buildSavePayload,
  buildSavePayloadWithPristineSections,
  baselineFromPlan,
  contentProjection,
  normalizeRaw,
  applyServerIdentity,
  isDirty as isDirtyFormula,
  markTemp,
  stripDeadIdentities,
  type EditorBaseline,
} from '../editor'
import {
  MORNING_EXERCISE_LABEL,
  buildAdoptedContent,
  emptyContentForm,
  serverToForm,
  type PlanContentForm,
} from '../../daily-plan-content'
import type { AdoptedContent } from '../../types'
import { desktopPreferences } from '../desktopPreferences'
import {
  activitySourcesForSave,
  applyLibrarySectionToForm,
  createLibraryApi,
  isLibrarySectionCode,
  libraryErrorMessage,
  libraryTitleFromSelectedSections,
  LIBRARY_CONTENT_SCHEMA_VERSION,
  LIBRARY_SECTIONS,
  layoutSectionToLibrarySection,
  librarySectionHasContent,
  librarySectionLabel,
  projectLibrarySectionContent,
  type ActivitySource,
  type LibraryActivityDetail,
  type LibraryApplyEvent,
  type LibrarySectionCode,
  type LibrarySectionContent,
  type LibraryShareInput,
} from '../library'
import {
  applyOtherCandidateToForm,
  otherBoardsProvided,
  type OtherBoardName,
} from '../daily-other-draft'
import {
  applyDailyLayoutSection,
  cloneDailyLayoutDraft,
  dailyLayoutDraftSignature,
  type DailyLayoutDraft,
  type DailyLayoutSectionKey,
} from '../daily-layout-draft'
import type { AdoptionPreview, AdoptionResult, AiTask, CandidateAdoptionOrigin, CandidateDetail, DailyPlan, Grade, LocalContext, OtherSection, SplitAdaptContinuation, TaskType } from '../types'
import type { SaveOutcome, BlockingDraft } from '../leave'
import ExportDialog from './ExportDialog.vue'
import AiTaskPanel from './AiTaskPanel.vue'
import CandidatePreview from './CandidatePreview.vue'
import HistoryPanel from './HistoryPanel.vue'
import LibraryBrowserDialog from './LibraryBrowserDialog.vue'
import LibraryShareDialog from './LibraryShareDialog.vue'
import { adaptEditFromRaw, splitEditFromRaw } from '../ai'
import {
  adaptRequirementUnmet,
  candidateAdaptBaseline,
  candidateAdaptProtocol,
  candidateProcessChange,
  sameAdaptProcess,
} from '../daily-process-change'
import { cloneUndoDocument, undoSnapshotEquals } from '../document-undo'
import {
  buildProcessRevisionInstruction,
  matchProcessUnitIndex,
  parseProcessRevisionInstruction,
  processChangeRedline,
  processDisplayRedline,
  processTargetFromChange,
  processTargetRedline,
  processUnitLabel,
  splitProcessUnits,
  type ProcessChangeMeta,
  type ProcessTarget,
} from '../process-compare'
import type { HistoryRestoreResult } from '../types'

const props = defineProps<{
  context: LocalContext
  planDate: string
  initialMode: 'open' | 'create'
  planId?: string
  frozen: boolean
  /** Stable App-owned left navigation rail; absent keeps the local left column. */
  navigationTarget?: string
}>()

const emit = defineEmits<{
  (e: 'register-editor', bridge: EditorBridge | null): void
  (e: 'leave', kind: 'calendar' | 'date' | 'settings', run: () => Promise<'left' | 'stayed'> | 'left' | 'stayed'): void
  (e: 'open-editor', date: string, mode: 'open' | 'create', planId?: string): void
  (e: 'open-settings', focusPrompt?: string): void
  (e: 'refresh-context'): void
  (e: 'export-busy', value: boolean): void
}>()

interface EditorBridge {
  isDirty: () => boolean
  identity: () => string
  settle: () => Promise<void>
  saveCurrent: () => Promise<SaveOutcome>
  blockingDraft?: () => BlockingDraft | null
}

interface SaveResult {
  status: SaveOutcome
  message?: string
  version?: number
}

interface ConflictState {
  attemptedVersion: number
  server: DailyPlan | null
}

interface IndeterminateState {
  planId: string
  expectedVersion: number
  /** Canonical JSON of the submitted payload for reconciliation. */
  submitted: string
}

interface DraftCreateUnknown {
  planDate: string
  /** Canonical JSON of the create payload. */
  submitted: string
  /** Sources actually applied to the original submitted content. */
  submittedSources: Record<string, ActivitySource>
  /** Form captured at submit time for identity backfill. */
  submittedForm: PlanContentForm
  /** Configuration version used by the original create request. */
  expectedConfigVersion: number | null
  /** Set after an explicit original-content retry returned CONFIG_VERSION_CONFLICT. */
  configConflict: boolean
  /** Latest configuration version reported by that conflict, when supplied. */
  latestConfigVersion: number | null
  /** Version sent by the latest explicit recovery attempt; pinned after an unknown result. */
  sentConfigVersion: number | null
}

interface DraftBaseline {
  raw: string
  content: string
}

type Phase =
  | 'loading'
  | 'ready'
  | 'saving'
  | 'conflict'
  | 'save_failed'
  | 'create_confirmation'
  | 'failed'

const WEEKDAY_LABELS = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']
const GRADE_LABELS: Record<string, string> = { small: '小班', middle: '中班', large: '大班' }
const POST_CONTEXT_LABELS: Record<string, string> = {
  area: '室内区域',
  outdoor: '户外',
  special_room: '专用室',
}
const LAYOUT_SECTIONS: Array<{
  key: DailyLayoutSectionKey
  label: string
  title: string
}> = [
  { key: 'raw', label: '原始教案', title: '原始教案（可选）' },
  { key: 'morning', label: '晨间活动', title: '晨间 · 体能大循环' },
  { key: 'talk', label: '晨间谈话', title: '晨间谈话' },
  { key: 'group', label: '集体活动', title: '集体活动' },
  { key: 'post', label: '活动后游戏', title: '集体活动后游戏' },
  { key: 'afternoon', label: '下午户外', title: '下午户外' },
  { key: 'reflection', label: '一日反思', title: '反思' },
]

interface LayoutModalOrigin {
  section: DailyLayoutSectionKey
  planId: string | null
  planDate: string
  editorKey: string
  version: number | null
  sessionEpoch: number
  editEpoch: number
}

const phase = ref<Phase>('loading')
const plan = ref<DailyPlan | null>(null)
const form = ref<PlanContentForm>(emptyContentForm())
const rawLessonPlan = ref('')
const baseline = ref<EditorBaseline | null>(null)
const draftActive = ref(false)
const draftBaseline = ref<DraftBaseline | null>(null)
const draftCreateUnknown = ref<DraftCreateUnknown | null>(null)
const draftRecoveryBusy = ref(false)
const editorKey = ref('')
const errorText = ref('')
const locked = ref(false)
const composing = ref(false)
const editEpoch = ref(0)
const conflict = ref<ConflictState | null>(null)
const indeterminate = ref<IndeterminateState | null>(null)
const datePickerValue = ref(props.planDate)
const exportOpen = ref(false)
const clearConfirmOpen = ref(false)
/** D2 W5: candidate review dialog (independent from the body editor). */
const candidateOpen = ref(false)
const candidateId = ref('')
const candidateSection = ref<OtherSection | null>(null)
const candidateDirectAdopt = ref(false)
const candidateDraftActive = ref(false)
const aiTaskDraftActive = ref(false)
/** #16: ordinary daily candidates render beside their own editing region. */
const candidateInline = ref(false)
const candidateInlineTarget = ref<HTMLElement | null>(null)
/**
 * The single AiTaskPanel keeps all AI task state/polling; its per-type rows
 * (triggers, receipts, recovery) render inside the panel dialog behind the
 * 任务 entry — operations are not repeated inside the reading document.
 */
const aiTaskPanelRef = ref<{
  trigger?: (taskType: TaskType, options?: { instruction?: string }) => Promise<AiTask | null>
  triggerOtherSection?: (section: OtherSection, instruction?: string) => Promise<AiTask | null>
  continueAfterSplit?: (input: SplitAdaptContinuation, isCurrent: () => boolean) => Promise<AiTask | null>
  observeReflectionTask?: (task: AiTask) => boolean
} | null>(null)
const aiTaskDialogOpen = ref(false)
const splitFlow = ref<{
  splitTaskId: string
  splitCandidateId: string
  planId: string
  contentVersion: number
  targetGrade: Grade
  adaptTaskId?: string
  /** The exact adapt candidate whose process may be merged into this split. */
  adaptCandidateId?: string
  status: 'pending' | 'ready' | 'failed' | 'unknown'
  process?: string
  /** New adapt-result operation/index metadata; absent for old candidates. */
  processChange?: ProcessChangeMeta | null
  originalProcess?: string
  /** Real protocol marker from the linked adapt candidate's dependencies. */
  adaptProtocol?: 'stage_v3' | 'stage_v2' | ''
  /** stage_v3 is the only current new-rule marker; top-level contract stays 2. */
  adaptNewRule?: boolean
  /** stage_v3: the result still equals the split baseline. */
  requirementUnmet?: boolean
  /** The teacher materialized/edited the reviewed process in the live draft. */
  reviewTouched?: boolean
  /** Live process when a linked revision/retry started, for single-copy review. */
  reviewSource?: string
  sourceGroup?: {
    theme: string
    objectives: string
    preparation: string
    key_points: string
    difficult_points: string
    process: string
  }
  sourceRawLesson?: string
  message?: string
  historical?: boolean
  autoFilled?: boolean
  applied?: boolean
  appliedVersion?: number
  /** stage_v3: the saved process still equals the split baseline. */
  savedWithoutAdaptation?: boolean
  cancelled?: boolean
  /** The current candidate can no longer be adopted for this draft. */
  adoptionBlocked?: boolean
} | null>(null)
interface SplitAdoptPending {
  requestId: string
  planId: string
  candidateId: string
  expectedVersion: number
  token: string
  edited: Record<string, unknown>
  epochAtAdopt: number
  /** ``draft`` = explicit save of the reviewed split; ``adapt`` = 同意修改. */
  reviewKind?: 'draft' | 'adapt'
}
const splitExplicitDisplay = ref<{
  planId: string
  splitCandidateId: string
  baseline: string
  target: ProcessTarget
} | null>(null)
const splitAdoptPending = ref<SplitAdoptPending | null>(null)
const splitAdoptBusy = ref(false)
const splitAdoptError = ref('')
let splitAdoptInFlight: Promise<void> | null = null
const splitStartGuard = ref<{
  planId: string
  version: number
  epoch: number
  content: string
} | null>(null)
/**
 * 2026-12-01: a teacher-initiated 修改指定内容 → 集体活动 process adaptation
 * fills the generated process back into the live draft once. The exact task,
 * plan version and untouched draft are pinned before the request, so a task
 * that succeeds after a record switch or a mid-generation edit is never
 * applied over the newer input.
 */
const genericAdaptAuto = ref<{
  taskId: string
  planId: string
  version: number
  epoch: number
  content: string
  instruction: string
} | null>(null)
const genericAdaptFillBusy = ref(false)
const genericAdaptHandled = new Set<string>()
/**
 * The last explicit one-step adapt result. While the live process still equals
 * that result, the one-copy redline compares against the exact input process
 * of this request, so only the generated unit is red. A manual edit or another
 * result ends this local display context and the normal split baseline returns.
 */
const explicitProcessDisplay = ref<{
  planId: string
  process: string
  baseline: string
  target: ProcessTarget | null
  /** New candidate metadata; the display then uses the exact unit index. */
  change?: ProcessChangeMeta | null
} | null>(null)
/** The four independent other-activity generation entries. */
const SECTION_AI: Array<{
  key: OtherSection
  layout: DailyLayoutSectionKey
  label: string
}> = [
  { key: 'morning_games', layout: 'morning', label: '晨间活动' },
  { key: 'morning_talk', layout: 'talk', label: '晨间谈话' },
  { key: 'post_group_games', layout: 'post', label: '活动后游戏' },
  { key: 'afternoon_outdoor', layout: 'afternoon', label: '下午户外' },
]
// Only the new live split task can start the pre-adoption adapt chain.
/**
 * 2026-11-22 continuous full preview: all columns stay mounted and visible in
 * one readable document. The directory buttons only locate a column; they no
 * longer hide the others. The default reading position is the preview top
 * (原始教案), matching where the document starts after every open/date switch.
 */
const layoutSection = ref<DailyLayoutSectionKey>('raw')
const layoutEditing = ref<DailyLayoutSectionKey | null>(null)
/**
 * 2026-11-30 teacher decision: each activity card is directly editable in the
 * reading document, and edits auto-save as real versions.  The existing
 * independent-copy dialog stays for the AI/other flows, while this inline
 * surface binds to the live form with the same dirty/save/conflict guards.
 */
const inlineEditing = ref<DailyLayoutSectionKey | null>(null)
const inlineSaveState = ref<'idle' | 'pending' | 'saving' | 'saved' | 'failed'>('idle')
let inlineSaveTimer: ReturnType<typeof setTimeout> | null = null
const inlineInputDisabled = computed(
  () =>
    props.frozen
    || !canEdit.value
    || historyRestoreBlocked.value
    || layoutEditing.value !== null
    || candidateOpen.value
    || candidateDraftActive.value
    || aiTaskDraftActive.value,
)
const layoutModalOpen = ref(false)
const layoutDraft = ref<DailyLayoutDraft>(
  cloneDailyLayoutDraft(emptyContentForm(), '', ''),
)
const layoutBaselineSignature = ref('')
const layoutOrigin = ref<LayoutModalOrigin | null>(null)
const layoutStale = ref(false)
const layoutComposing = ref(false)
let layoutFocusReturn: HTMLElement | null = null
/**
 * Direct-fill outcome for a successful other-activities task. `applied` means
 * the generated boards entered the current form draft; `pending` means the
 * draft had newer edits and the teacher can still choose to fill explicitly.
 */
const otherGenerated = ref<{
  candidateId: string
  taskId: string
  contentVersion: number
  boards: OtherBoardName[]
  targetSection?: OtherSection | null
  state: 'applied' | 'pending'
  message: string
} | null>(null)
const otherFillBusy = ref(false)
/** D3-A: history dialog and its restore write protection. */
const historyOpen = ref(false)
const historyBusy = ref(false)
const historySettling = ref(false)
const conflictNotice = ref('')
/**
 * 修改指定内容 shows the column dropdown and the modification requirement in
 * one step; submitting still asks for the teacher's explicit click. The old
 * extra "AI 生成 / 定向修改" layer is gone. 任务 stays the auxiliary entry for
 * AI task history and version history.
 */
const modifyOpen = ref(false)
const modifySection = ref<DailyLayoutSectionKey>('group')
const modifyInstruction = ref('')
const tasksOpen = ref(false)
/** 2026-11-29 school activity library: browse/import and share/update. */
const libraryShareOpen = ref(false)
const libraryShareMode = ref<'create' | 'update'>('create')
const librarySharePrefill = ref<LibraryActivityDetail | null>(null)
const libraryBrowserOpen = ref(false)
const libraryInitialSection = ref<LibrarySectionCode | null>(null)
const librarySources = ref<
  Partial<Record<LibrarySectionCode, ActivitySource>>
>({})
const libraryApi = createLibraryApi()
let autoShareQueue: Promise<void> = Promise.resolve()
let autoSharedVersion = ''
const dailyShareChoice = computed(
  () => desktopPreferences.state.dailyShareChoice,
)
const dailyShareReady = computed(() => desktopPreferences.ready.value)
const dailyShareEnabled = computed(
  () => dailyShareReady.value && dailyShareChoice.value === 'enabled',
)
/** The auxiliary rail is the one place to grant or revoke share consent. */
function chooseDailyShare(value: 'enabled' | 'disabled'): void {
  void desktopPreferences.update({ dailyShareChoice: value })
}
function toggleDailyShare(value: string | number | boolean): void {
  chooseDailyShare(value === true || value === 'true' ? 'enabled' : 'disabled')
}
/** Section elements of the continuous document, used for locate/scroll only. */
const sectionEls = ref<Partial<Record<DailyLayoutSectionKey, HTMLElement | null>>>({})
/** The document head: every fresh open/date switch starts reading here. */
const docHeadEl = ref<HTMLElement | null>(null)
/** The action rail: the reveal target in the narrow layout where it sits on top. */
const actionsRailEl = ref<HTMLElement | null>(null)
/** The sticky toolbar can wrap; the sticky rail must start below its real height. */
const toolbarEl = ref<HTMLElement | null>(null)
const toolbarHeight = ref(0)
const editorToolbarStyle = computed(() => (
  toolbarHeight.value > 0
    ? { '--editor-toolbar-height': `${toolbarHeight.value}px` }
    : undefined
))
let toolbarResizeObserver: ResizeObserver | null = null
function measureEditorToolbar(): void {
  const height = toolbarEl.value?.getBoundingClientRect?.().height
  if (typeof height === 'number' && Number.isFinite(height)) {
    toolbarHeight.value = Math.max(0, Math.ceil(height))
  }
}
let revealedDocTop = false

/**
 * Narrow (<=1100px) layout: the single column shows the action group above
 * the reading body. Read the shared media query so the reveal and the layout
 * can never disagree. Guarded for non-DOM harnesses (no matchMedia → wide).
 */
function narrowActionsViewport(): boolean {
  try {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
      return false
    }
    return window.matchMedia('(max-width: 1100px)').matches
  } catch {
    return false
  }
}

let inFlight: Promise<SaveResult> | null = null
let draftReconcileSeq = 0

const librarySourcePayload = computed<Record<string, ActivitySource>>(
  () => activitySourcesForSave(form.value, librarySources.value),
)
/** A provenance-only explicit replacement of identical text is still a save. */
const libraryProvenanceDirty = computed(
  () => Object.keys(librarySourcePayload.value).length > 0,
)

const dirty = computed(() => {
  if (libraryProvenanceDirty.value) return true
  if (draftActive.value) {
    if (!draftBaseline.value) return false
    return (
      normalizeRaw(rawLessonPlan.value) !== draftBaseline.value.raw ||
      contentProjection(form.value) !== draftBaseline.value.content
    )
  }
  if (!baseline.value) return false
  return isDirtyFormula(form.value, rawLessonPlan.value, baseline.value)
})

const canEdit = computed(
  () => phase.value === 'ready' || phase.value === 'saving' || phase.value === 'save_failed' || phase.value === 'conflict',
)
// Editing is allowed in ready/conflict/save_failed; blocked while a save is
// in flight (locked), while the window closing is finally allowed (frozen),
// and during load/creating phases.
/**
 * A restore is a write of its own. While it is in flight or its outcome is
 * unknown, no save/adopt/leave may write through the same editor. Read-only
 * history viewing is not part of this block.
 */
const historyRestoreBlocked = computed(
  () => historyBusy.value || historySettling.value,
)

const editDisabled = computed(
  () =>
    !canEdit.value ||
    locked.value ||
    props.frozen ||
    phase.value === 'saving' ||
    historyRestoreBlocked.value,
)

const layoutDialogTitle = computed(() => {
  const section = layoutEditing.value
  if (!section) return '编辑本栏'
  const meta = LAYOUT_SECTIONS.find((item) => item.key === section)
  return `编辑「${meta?.title ?? '本栏'}」`
})
/** True only while the modal draft differs from what was opened. */
const layoutDraftDirty = computed(
  () =>
    layoutEditing.value !== null
    && layoutOrigin.value !== null
    && (layoutComposing.value
      || dailyLayoutDraftSignature(layoutDraft.value, layoutEditing.value)
        !== layoutBaselineSignature.value),
)
function clearInlineSaveTimer(): void {
  if (inlineSaveTimer !== null) {
    clearTimeout(inlineSaveTimer)
    inlineSaveTimer = null
  }
}
async function autoSaveInlineEdits(): Promise<void> {
  clearInlineSaveTimer()
  if (!inlineEditing.value || !dirty.value) return
  if (props.frozen || !canEdit.value || historyRestoreBlocked.value) return
  inlineSaveState.value = 'saving'
  const outcome = await saveCurrent({ adoptReviewedSplit: true })
  inlineSaveState.value = outcome === 'saved' || outcome === 'unchanged'
    ? 'saved'
    : 'failed'
}
function onInlineInput(): void {
  touchEpoch()
  inlineSaveState.value = 'pending'
  clearInlineSaveTimer()
  inlineSaveTimer = setTimeout(() => {
    void autoSaveInlineEdits()
  }, 2500)
}
/**
 * Opening the direct process editor must show the same text the reading page
 * shows. A ready in-memory adapt result becomes the local draft here (still no
 * SQLite write); canceling the split review restores the original below.
 */
function materializeReviewedProcess(): void {
  const reviewed = activeReviewedProcess.value
  if (!reviewed) return
  reviewed.flow.reviewTouched = true
  if (form.value.group_activity.process === reviewed.text) return
  form.value = {
    ...form.value,
    group_activity: {
      ...form.value.group_activity,
      process: reviewed.text,
    },
  }
  editEpoch.value += 1
}

function startInlineEdit(section: DailyLayoutSectionKey): void {
  if (inlineInputDisabled.value) return
  if (inlineEditing.value && inlineEditing.value !== section) {
    void finishInlineEdit(false)
  }
  if (section === 'group') materializeReviewedProcess()
  inlineEditing.value = section
  layoutSection.value = section
  inlineSaveState.value = 'idle'
}
async function finishInlineEdit(scroll = true): Promise<void> {
  const section = inlineEditing.value
  clearInlineSaveTimer()
  if (dirty.value) await autoSaveInlineEdits()
  // A failed/unknown save keeps the inline card and every typed value open for
  // immediate repair; only a clean/saved card closes.
  if (dirty.value) return
  // Switching directly from one card to another changes the ref while this
  // save is in flight; only the section that initiated the close may clear it.
  if (inlineEditing.value === section) inlineEditing.value = null
  if (scroll && section) {
    await nextTick()
    scrollLayoutSection(section)
  }
}
function toggleInlineEdit(section: DailyLayoutSectionKey): void {
  if (inlineEditing.value === section) void finishInlineEdit()
  else startInlineEdit(section)
}
function inlineSaveLabel(): string {
  if (inlineSaveState.value === 'pending') return '修改待自动保存'
  if (inlineSaveState.value === 'saving') return '正在自动保存…'
  if (inlineSaveState.value === 'failed') return '自动保存未完成，请按上方提示处理'
  if (inlineSaveState.value === 'saved') {
    const version = plan.value?.current_content_version
    return version ? `已自动保存为 v${version}` : '已自动保存'
  }
  return '修改会自动保存'
}

/** Stale identity or any non-writable page state disables filling back. */
const layoutConfirmDisabled = computed(
  () => layoutStale.value || editDisabled.value,
)

const weekLabel = computed(() => {
  if (!plan.value) return ''
  const weekday = WEEKDAY_LABELS[plan.value.weekday - 1] || ''
  return `第${plan.value.week_number}周${weekday ? ` · ${weekday}` : ''}`
})

const conflictServerRaw = computed(
  () => conflict.value?.server?.content.raw_lesson_plan || '（空）',
)
const conflictServerContent = computed(() =>
  JSON.stringify(conflict.value?.server?.content.adopted_content ?? {}, null, 2),
)

function touchEpoch(): void {
  editEpoch.value += 1
}

/**
 * Read by AI panels after their protective save. A shared in-flight save may
 * have captured an earlier snapshot; the panel must not build AI input from
 * that older version while the live form still has later input.
 */
function formDirtyForAi(): boolean {
  return dirty.value
}

// -- continuous full preview: locate only, editing stays in dialogs ----------

function setSectionEl(section: DailyLayoutSectionKey, el: unknown): void {
  sectionEls.value[section] = (el as HTMLElement | null) ?? null
}

/** Reading document only: locating a column never writes anything. */
function scrollLayoutSection(section: DailyLayoutSectionKey): void {
  const el = sectionEls.value[section]
  if (el && typeof el.scrollIntoView === 'function') {
    el.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }
}

function focusLayoutSection(section: DailyLayoutSectionKey): void {
  layoutSection.value = section
  scrollLayoutSection(section)
}

/**
 * A fresh open (or date switch) starts reading at the preview top, never at
 * whatever scroll offset the previous page/day left behind. One-shot per
 * editor instance; later candidate/AI/recovery flows may still locate.
 *
 * In the narrow layout the action group sits above the document: reveal the
 * action bar itself so the first open keeps the main actions on screen and
 * never scrolls them off; the reading body follows right below.
 */
function revealDocTopOnce(): void {
  if (revealedDocTop) return
  revealedDocTop = true
  void nextTick().then(() => {
    const el = narrowActionsViewport()
      ? (actionsRailEl.value ?? docHeadEl.value)
      : docHeadEl.value
    if (el && typeof el.scrollIntoView === 'function') {
      el.scrollIntoView({ behavior: 'auto', block: 'start' })
    }
  })
}

function selectLayoutSection(section: DailyLayoutSectionKey): void {
  if (layoutEditing.value) return
  focusLayoutSection(section)
}

function focusLayoutReturn(): void {
  const target = layoutFocusReturn
  layoutFocusReturn = null
  if (!target || typeof target.focus !== 'function') return
  if (target.isConnected === false) return
  target.focus()
}

/**
 * The page can change under an open modal (adoption read-back, save receipt,
 * history restore). The modal keeps its copy, but its confirm is disabled so a
 * stale dialog can never overwrite the newer page content.
 */
function markLayoutStale(): void {
  if (layoutEditing.value) layoutStale.value = true
}

function layoutOriginCurrent(): boolean {
  const origin = layoutOrigin.value
  if (!origin || layoutEditing.value !== origin.section) return false
  if (props.planDate !== origin.planDate) return false
  if (editorKey.value !== origin.editorKey) return false
  if (getSessionEpoch() !== origin.sessionEpoch) return false
  if ((plan.value?.id ?? null) !== origin.planId) return false
  if ((plan.value?.current_content_version ?? null) !== origin.version) return false
  if (editEpoch.value !== origin.editEpoch) return false
  return true
}

function openLayoutEditor(section: DailyLayoutSectionKey = layoutSection.value): void {
  if (layoutEditing.value) return
  if (editDisabled.value) {
    ElMessage.warning('当前不可编辑：请先处理保存、冲突或窗口状态')
    return
  }
  if (candidateOpen.value || candidateDraftActive.value) {
    ElMessage.warning('候选预览有未采用的编辑：请先处理当前候选')
    return
  }
  if (historyRestoreBlocked.value) {
    ElMessage.warning('历史恢复正在提交或结果待核对：暂不能编辑本栏')
    return
  }
  if (historyOpen.value) {
    ElMessage.warning('历史记录窗口已打开：请先关闭历史后再编辑本栏')
    return
  }
  // The modal uses its own copy; stop the inline surface first so the two
  // editing areas can never compete for the same field.
  clearInlineSaveTimer()
  inlineEditing.value = null
  layoutSection.value = section
  layoutEditing.value = section
  layoutOrigin.value = {
    section,
    planId: plan.value?.id ?? null,
    planDate: props.planDate,
    editorKey: editorKey.value,
    version: plan.value?.current_content_version ?? null,
    sessionEpoch: getSessionEpoch(),
    editEpoch: editEpoch.value,
  }
  layoutDraft.value = cloneDailyLayoutDraft(
    form.value,
    rawLessonPlan.value,
    reflectionMaterials.value,
  )
  if (section === 'group') {
    // The modal uses a copy; start it from the same reviewed text the reading
    // page shows, without changing the live draft when the dialog is canceled.
    const reviewed = activeReviewedProcess.value
    if (reviewed) layoutDraft.value.form.group_activity.process = reviewed.text
  }
  layoutBaselineSignature.value = dailyLayoutDraftSignature(layoutDraft.value, section)
  layoutStale.value = false
  layoutComposing.value = false
  layoutFocusReturn =
    typeof document !== 'undefined'
      ? (document.activeElement as HTMLElement | null)
      : null
  layoutModalOpen.value = true
}

/** Cancel always discards the modal copy; the live draft stays byte-equivalent. */
function cancelLayoutEdit(): void {
  layoutModalOpen.value = false
  layoutEditing.value = null
  layoutOrigin.value = null
  layoutBaselineSignature.value = ''
  layoutStale.value = false
  layoutComposing.value = false
  void nextTick().then(focusLayoutReturn)
}

function onLayoutDialogUpdate(value: boolean): void {
  if (!value) cancelLayoutEdit()
}

/** Keep modal IME events out of the body epoch and track their lifecycle. */
function beginLayoutComposition(event?: Event): void {
  event?.stopPropagation?.()
  layoutComposing.value = true
}

function endLayoutComposition(event?: Event): void {
  event?.stopPropagation?.()
  layoutComposing.value = false
}

/** Wait for the modal's IME composition to commit before merging the copy. */
async function settleLayoutComposition(): Promise<void> {
  while (layoutComposing.value) {
    await sleep(30)
  }
  await nextTick()
}

/** A write-state change while the dialog is open keeps the entered copy. */
function layoutConfirmBlockedReason(): string {
  if (props.frozen) return '窗口正在关闭：未填回，弹窗内容仍保留'
  if (locked.value || phase.value === 'saving') {
    return '正在保存或处理写入：未填回，弹窗内容仍保留'
  }
  if (historyRestoreBlocked.value) {
    return '历史恢复正在提交或结果待核对：未填回，弹窗内容仍保留'
  }
  if (!canEdit.value || editDisabled.value) {
    return '当前页面状态不可编辑：未填回，弹窗内容仍保留'
  }
  return ''
}

/**
 * Confirm only fills the live draft column. It never calls save/adopt/create,
 * so the normal dirty state, save button, conflict and leave protections stay
 * authoritative for the business version.
 */
async function confirmLayoutEdit(): Promise<void> {
  const requestedOrigin = layoutOrigin.value
  await settleLayoutComposition()
  if (!requestedOrigin || layoutOrigin.value !== requestedOrigin) return
  const origin = requestedOrigin
  if (!layoutOriginCurrent()) {
    layoutStale.value = true
    ElMessage.warning(
      '打开本栏编辑后页面或版本已变化：未填回，原内容与新内容均保留，请取消后重新编辑',
    )
    return
  }
  const blocked = layoutConfirmBlockedReason()
  if (blocked) {
    ElMessage.warning(blocked)
    return
  }
  if (origin.section === 'group' && splitFlow.value) {
    const reviewed = activeReviewedProcess.value
    if (reviewed && layoutDraft.value.form.group_activity.process !== reviewed.text) {
      splitFlow.value.reviewTouched = true
    }
  }
  form.value = applyDailyLayoutSection(
    layoutDraft.value,
    form.value,
    origin.section,
  )
  if (origin.section === 'raw') rawLessonPlan.value = layoutDraft.value.raw
  if (origin.section === 'reflection') {
    reflectionMaterials.value = layoutDraft.value.materials
  }
  touchEpoch()
  layoutModalOpen.value = false
  layoutEditing.value = null
  layoutOrigin.value = null
  layoutBaselineSignature.value = ''
  layoutStale.value = false
  layoutComposing.value = false
  ElMessage.success('已填回当前草稿，尚未保存业务版本')
  void nextTick().then(focusLayoutReturn)
}

function postContextLabel(kind: string): string {
  return POST_CONTEXT_LABELS[kind] ?? kind
}

function applyPlan(
  next: DailyPlan,
  options: { preserveEditorKey?: boolean; preserveInlineEdit?: boolean } = {},
): void {
  clearInlineSaveTimer()
  if (!options.preserveInlineEdit) {
    inlineEditing.value = null
    inlineSaveState.value = 'idle'
  }
  markLayoutStale()
  clearLibrarySources()
  plan.value = next
  form.value = serverToForm(next.content.adopted_content)
  rawLessonPlan.value = next.content.raw_lesson_plan ?? ''
  baseline.value = baselineFromPlan(next)
  draftActive.value = false
  draftBaseline.value = null
  draftCreateUnknown.value = null
  if (!options.preserveEditorKey) editorKey.value = next.id
  conflict.value = null
  conflictNotice.value = ''
  indeterminate.value = null
  errorText.value = ''
  // An applied fill is now the saved baseline; a pending result stays visible
  // so the teacher can still make the explicit recovery decision.
  if (otherGenerated.value?.state === 'applied') otherGenerated.value = null
  const explicit = explicitProcessDisplay.value
  if (
    explicit
    && (
      explicit.planId !== next.id
      || explicit.process !== (next.content.adopted_content.group_activity?.process ?? '')
    )
  ) {
    explicitProcessDisplay.value = null
  }
  phase.value = 'ready'
  resetDailyUndo()
}

function clearLibrarySources(): void {
  librarySources.value = {}
}

function libraryBlockedReason(): string {
  if (props.frozen) return '窗口正在关闭或已锁定：暂不能使用园本活动库'
  if (locked.value || phase.value === 'saving') {
    return '正在保存或处理写入：暂不能使用园本活动库'
  }
  if (indeterminate.value || draftCreateUnknown.value || draftRecoveryBusy.value) {
    return '保存结果待核对：请先核对服务端内容后再使用园本活动库'
  }
  if (layoutEditing.value) return '请先确定或取消当前栏目的编辑，再使用园本活动库'
  if (candidateOpen.value || candidateDraftActive.value) {
    return '候选预览有未采用的编辑：请先处理当前候选'
  }
  if (historyOpen.value || historyRestoreBlocked.value) {
    return '版本历史或恢复正在处理：请先关闭历史后再使用园本活动库'
  }
  if (aiTaskDraftActive.value) {
    return 'AI 任务编辑尚未处理：请先完成或取消当前任务编辑'
  }
  return ''
}

function pendingActivitySources(): Record<string, ActivitySource> {
  return librarySourcePayload.value
}

function withActivitySources<T extends Record<string, unknown>>(
  payload: T,
): T & { activity_sources?: Record<string, ActivitySource> } {
  const sources = pendingActivitySources()
  return Object.keys(sources).length
    ? { ...payload, activity_sources: sources }
    : payload
}

/**
 * Consent-based automatic publication.  It runs after the local save has
 * already committed, so a library/network failure can only produce a notice
 * and never rolls back the teacher's plan.  One activity per plan is updated
 * in place; an identical saved version is never published twice.
 */
function autoShareUnavailable(error: unknown): boolean {
  const candidate = error as { status?: number; code?: string }
  return candidate?.code === 'COLLABORATION_PROXY_ENDPOINT'
    || candidate?.status === 404
    || candidate?.status === 405
}

function scheduleAutoShare(plan: DailyPlan): void {
  if (!dailyShareEnabled.value) return
  autoShareQueue = autoShareQueue
    .then(() => autoShareSavedPlan(plan))
    .catch((error) => {
      if (autoShareUnavailable(error)) {
        ElMessage.warning('本地已保存；当前服务端尚未支持幂等分享，本次分享暂时未同步，本地草稿已保留。不会跨重启重复发布。')
        return
      }
      ElMessage.warning(
        `本地已保存，但园本活动库自动上传失败：${libraryErrorMessage(error, '请稍后在园本分享中重试')}`,
      )
    })
}

async function autoShareSavedPlan(plan: DailyPlan): Promise<void> {
  if (!dailyShareEnabled.value) return
  const versionKey = `${plan.id}:${plan.current_content_version}`
  if (versionKey === autoSharedVersion) return
  const sections: Array<{
    section_code: LibrarySectionCode
    content_schema_version: number
    content: LibrarySectionContent
  }> = []
  for (const meta of LIBRARY_SECTIONS) {
    const content = projectLibrarySectionContent(
      meta.code,
      plan.content.adopted_content,
    )
    if (librarySectionHasContent(meta.code, content)) {
      sections.push({
        section_code: meta.code,
        content_schema_version: LIBRARY_CONTENT_SCHEMA_VERSION,
        content,
      })
    }
  }
  if (!sections.length) return
  const title = libraryTitleFromSelectedSections(sections).trim()
    || '日计划活动'
  const input: LibraryShareInput = {
    title: title.slice(0, 100),
    age_band: (plan.grade === 'small' || plan.grade === 'middle' || plan.grade === 'large')
      ? plan.grade
      : classGrade.value,
    summary: null,
    tags: [],
    teaching_tip: null,
    sections,
  }
  // The server derives the activity identity from the authenticated teacher
  // and this plan id, so a restart, a lost response or a repeated version
  // returns the same activity/version instead of publishing a duplicate.
  await libraryApi.autoShare({
    ...input,
    plan_id: plan.id,
    share_rev: plan.current_content_version,
  })
  autoSharedVersion = versionKey
  ElMessage.success('本地已保存；已按你的同意自动更新园本活动库')
}

function openLibraryShare(): void {
  const blocked = libraryBlockedReason()
  if (blocked) {
    ElMessage.warning(blocked)
    return
  }
  if (draftActive.value || !plan.value) {
    ElMessage.warning('请先保存当天计划，再从最近保存的内容分享到园本活动库')
    return
  }
  libraryShareMode.value = 'create'
  librarySharePrefill.value = null
  libraryShareOpen.value = true
}

function openLibraryUpdate(detail: LibraryActivityDetail): void {
  const blocked = libraryBlockedReason()
  if (blocked) {
    ElMessage.warning(blocked)
    return
  }
  libraryShareMode.value = 'update'
  librarySharePrefill.value = detail
  libraryBrowserOpen.value = false
  libraryShareOpen.value = true
}

function onLibraryShareOpen(value: boolean): void {
  libraryShareOpen.value = value
  if (!value) librarySharePrefill.value = null
}

function onLibraryShared(_detail: LibraryActivityDetail): void {
  libraryShareOpen.value = false
  librarySharePrefill.value = null
}

function onLibraryBrowserOpen(value: boolean): void {
  libraryBrowserOpen.value = value
  if (!value) libraryInitialSection.value = null
}

function openLibraryBrowser(section: DailyLayoutSectionKey | null = null): void {
  const blocked = libraryBlockedReason()
  if (blocked) {
    ElMessage.warning(blocked)
    return
  }
  libraryInitialSection.value = section ? layoutSectionToLibrarySection(section) : null
  libraryBrowserOpen.value = true
}

function applyLibraryToDraft(event: LibraryApplyEvent): void {
  const blocked = libraryBlockedReason()
  if (blocked) {
    ElMessage.warning(blocked)
    return
  }
  if (editDisabled.value) {
    ElMessage.warning('当前页面不可编辑：未带入，园本活动查找内容仍保留')
    return
  }
  const live = form.value
  const liveAdopted = buildAdoptedContent(live)
  let next = live
  const applied: string[] = []
  const skipped: string[] = []
  for (const item of event.sections) {
    const code = item.section_code
    if (!isLibrarySectionCode(code)) continue
    const content = projectLibrarySectionContent(code, {
      [code]: item.content,
    })
    if (!librarySectionHasContent(code, content)) continue
    const existing = projectLibrarySectionContent(code, liveAdopted)
    const hasExisting = librarySectionHasContent(code, existing)
    if (hasExisting && event.replace[code] !== true) {
      skipped.push(librarySectionLabel(code))
      continue
    }
    next = applyLibrarySectionToForm(next, code, content)
    librarySources.value = {
      ...librarySources.value,
      [code]: {
        activity_id: event.activity_id,
        version_no: event.version_no,
      },
    }
    applied.push(librarySectionLabel(code))
  }
  if (!applied.length) {
    ElMessage.warning(
      skipped.length
        ? `${skipped.join('、')}在本班已有内容，已默认保留；如需替换请逐栏勾选后重试`
        : '所选栏目没有可带入的内容，编辑现场未改变',
    )
    return
  }
  form.value = next
  touchEpoch()
  markLayoutStale()
  libraryBrowserOpen.value = false
  ElMessage.success(`已带入：${applied.join('、')}；其余栏目与原教案保持原值；保存后记录来源版本`)
  if (skipped.length) {
    ElMessage.info(`${skipped.join('、')}已有内容，已默认保留`)
  }
  if (event.warnings.length) {
    ElMessage.warning(event.warnings[0].message)
  }
}

function startDraft(): void {
  clearInlineSaveTimer()
  inlineEditing.value = null
  inlineSaveState.value = 'idle'
  markLayoutStale()
  clearLibrarySources()
  plan.value = null
  form.value = emptyContentForm()
  rawLessonPlan.value = ''
  otherGenerated.value = null
  explicitProcessDisplay.value = null
  baseline.value = null
  draftActive.value = true
  draftBaseline.value = {
    raw: '',
    content: contentProjection(form.value),
  }
  draftCreateUnknown.value = null
  editorKey.value = `draft:${props.planDate}`
  conflict.value = null
  conflictNotice.value = ''
  indeterminate.value = null
  errorText.value = ''
  phase.value = 'ready'
  resetDailyUndo()
}

function stableContent(value: unknown): string {
  const walk = (input: unknown): unknown => {
    if (Array.isArray(input)) return input.map(walk)
    if (!input || typeof input !== 'object') return input
    const output: Record<string, unknown> = {}
    for (const key of Object.keys(input as Record<string, unknown>).sort()) {
      // Server-issued group/game ids and in-memory temp keys are not content
      // differences; a legal id backfill must not look like another draft.
      if (key === 'group_id' || key === 'game_id' || key === '_tmp') continue
      output[key] = walk((input as Record<string, unknown>)[key])
    }
    return output
  }
  return JSON.stringify(walk(value))
}

function submittedDraftPayload(state: DraftCreateUnknown): {
  raw_lesson_plan: string
  adopted_content: AdoptedContent
} {
  return JSON.parse(state.submitted) as {
    raw_lesson_plan: string
    adopted_content: AdoptedContent
  }
}

function draftConfigReady(state: DraftCreateUnknown): boolean {
  if (!state.configConflict) return true
  const contextVersion = props.context.config_version
  if (typeof contextVersion !== 'number') return false
  if (state.latestConfigVersion !== null) return contextVersion >= state.latestConfigVersion
  return contextVersion !== state.expectedConfigVersion
}

function serverMatchesDraftSubmission(server: DailyPlan, state: DraftCreateUnknown): boolean {
  const submitted = submittedDraftPayload(state)
  return (
    normalizeRaw(server.content.raw_lesson_plan) === normalizeRaw(submitted.raw_lesson_plan) &&
    stableContent(server.content.adopted_content) === stableContent(submitted.adopted_content)
  )
}

function liveMatchesDraftSubmission(state: DraftCreateUnknown): boolean {
  const submitted = submittedDraftPayload(state)
  return (
    normalizeRaw(rawLessonPlan.value) === normalizeRaw(submitted.raw_lesson_plan) &&
    JSON.stringify(form.value) === JSON.stringify(state.submittedForm)
  )
}

function applyConfirmedDraft(server: DailyPlan, state: DraftCreateUnknown): void {
  if (liveMatchesDraftSubmission(state)) {
    applyPlan(server, { preserveEditorKey: true })
    ElMessage.success('已确认服务端创建了本次草稿')
    return
  }
  // The receipt rebases only the original submitted create. Later text,
  // structure and temporary-key positions stay live; only server-issued group
  // and game ids are backfilled onto the still-matching temporary objects.
  applyServerBaselineKeepingInput(server, state.submittedSources)
  applyServerIdentity(form.value, state.submittedForm, server.content.adopted_content)
  draftActive.value = false
  draftBaseline.value = null
  draftCreateUnknown.value = null
  indeterminate.value = null
  conflict.value = null
  errorText.value = '已确认创建；核对前后的新输入仍保留，请再次保存'
  phase.value = 'ready'
  ElMessage.success('已确认服务端创建了本次草稿')
  ElMessage.warning('核对期间的新输入仍保留，请再次保存')
}

function enterExistingCreateConflict(existing: DailyPlan, notice: string): void {
  plan.value = existing
  baseline.value = baselineFromPlan(existing)
  draftActive.value = false
  draftBaseline.value = null
  draftCreateUnknown.value = null
  indeterminate.value = null
  conflict.value = {
    attemptedVersion: existing.current_content_version,
    server: existing,
  }
  conflictNotice.value = notice
  errorText.value = ''
  phase.value = 'conflict'
}

function applyServerBaselineKeepingInput(
  next: DailyPlan,
  savedSources: Record<string, ActivitySource> = {},
): void {
  // Only sources actually included in the committed request are now on the
  // server. A source added after the request (or otherwise not submitted)
  // still belongs to the surviving live draft and must stay pending.
  const remaining = { ...librarySources.value }
  for (const code of Object.keys(savedSources)) {
    if (isLibrarySectionCode(code)) delete remaining[code]
  }
  librarySources.value = remaining
  plan.value = next
  baseline.value = baselineFromPlan(next)
}

async function load(): Promise<void> {
  phase.value = 'loading'
  errorText.value = ''
  try {
    if (props.initialMode === 'create') {
      try {
        const existing = await apiGet<DailyPlan>(
          `/api/daily-plans/by-date?date=${encodeURIComponent(props.planDate)}`,
        )
        applyPlan(existing)
        revealDocTopOnce()
      } catch (err) {
        if (err instanceof ApiError && err.status === 404) {
          startDraft()
          revealDocTopOnce()
          return
        }
        errorText.value =
          err instanceof ApiError ? err.message : `读取日计划失败：${String(err)}`
        phase.value = 'failed'
      }
      return
    }
    const found = props.planId
      ? await apiGet<DailyPlan>(`/api/daily-plans/${pathSegment(props.planId)}`)
      : await apiGet<DailyPlan>(
          `/api/daily-plans/by-date?date=${props.planDate}`,
        )
    applyPlan(found)
    revealDocTopOnce()
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) {
      phase.value = 'create_confirmation'
      return
    }
    errorText.value =
      err instanceof ApiError ? err.message : `读取日计划失败：${String(err)}`
    phase.value = 'failed'
  }
}

async function confirmCreate(): Promise<void> {
  phase.value = 'loading'
  try {
    const created = await apiPost<DailyPlan>('/api/daily-plans', {
      plan_date: props.planDate,
      expected_config_version: props.context.config_version,
    })
    applyPlan(created)
    revealDocTopOnce()
  } catch (err) {
    if (err instanceof ApiError && err.code === 'CONFIG_VERSION_CONFLICT') {
      // The page's read configuration went stale: refresh the context so the
      // user re-clicks create with the current date interpretation (§10.1).
      emit('refresh-context')
      errorText.value = '配置已更新：请重新查看日期状态后再点击创建'
    } else {
      errorText.value =
        err instanceof ApiError ? err.message : `创建日计划失败：${String(err)}`
    }
    phase.value = 'create_confirmation'
  }
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

async function settleComposition(): Promise<void> {
  // An active IME composition keeps receiving its final events: wait until
  // compositionend, then one Vue update tick before locking anything.
  while (composing.value) {
    await sleep(30)
  }
  await nextTick()
  await sleep(0)
}

async function enterConflict(planId: string, attemptedVersion: number): Promise<void> {
  let server: DailyPlan | null = null
  try {
    server = await apiGet<DailyPlan>(`/api/daily-plans/${pathSegment(planId)}`)
  } catch {
    server = null
  }
  conflict.value = { attemptedVersion, server }
  conflictNotice.value = ''
  phase.value = 'conflict'
}

async function waitIndeterminate(planId: string, expectedVersion: number, submitted: string): Promise<void> {
  indeterminate.value = { planId, expectedVersion, submitted }
  phase.value = 'save_failed'
}

// -- save --------------------------------------------------------------------

interface SaveOptions {
  /**
   * True only for the explicit 保存 button or ending an inline direct edit.
   * Candidate/history/AI/leave pre-saves keep false so nothing is adopted
   * before the teacher's save decision.
   */
  adoptReviewedSplit?: boolean
}

async function saveCurrent(options: SaveOptions = {}): Promise<SaveOutcome> {
  if (historyRestoreBlocked.value) {
    // The restore is the only write allowed until it is confirmed/unknown
    // resolution; never race a PATCH against it.
    return 'indeterminate'
  }
  // A save clicked immediately after 同意修改 must wait for the accepted text
  // to be committed, then save any other live edits on top of that version.
  if (splitAdoptInFlight) await splitAdoptInFlight
  if (inFlight) {
    const result = await inFlight
    if (!options.adoptReviewedSplit) return result.status
    if (result.status !== 'saved' && result.status !== 'unchanged') {
      return result.status
    }
    // A shared background save just completed; the teacher's explicit save
    // still needs to establish the reviewed split baseline below.
  }
  if (draftCreateUnknown.value || draftRecoveryBusy.value) return 'indeterminate'
  if (!draftActive.value && (!plan.value || !baseline.value)) return 'failed'
  if (draftActive.value && !draftBaseline.value) return 'failed'
  if (conflict.value) return 'conflict'
  if (indeterminate.value) {
    // The result of the previous submission is still unverified: a normal
    // save/leave must not silently PATCH again. Only the explicit reconcile
    // (or the explicit conflict/resubmit flow) resolves this state (R2).
    return 'indeterminate'
  }
  if (splitAdoptPending.value) {
    // A split adoption may already have committed. Never PATCH over it until
    // the original receipt is queried.
    return 'indeterminate'
  }
  // The in-flight slot is claimed *before* waiting for the composition: a
  // "clean" page can still be composing the last characters, and the dirty
  // check must happen only after the final text reached the model (R15).
  // Claiming the slot first also means two saves share one wait and one
  // PATCH instead of double-submitting after settlement.
  const promise = runGuardedSave(options)
  inFlight = promise
  try {
    return (await promise).status
  } finally {
    inFlight = null
  }
}

async function runGuardedSave(options: SaveOptions = {}): Promise<SaveResult> {
  await settleComposition()
  if (!dirty.value) {
    // An explicit save on an untouched reviewed split still adopts it so the
    // immutable baseline/provenance is created. Autosave only runs when dirty.
    if (options.adoptReviewedSplit && reviewedSplitDraft()) {
      return performSave(options)
    }
    return { status: 'unchanged' }
  }
  return performSave(options)
}

async function performCreate(): Promise<SaveResult> {
  const snapshotEpoch = editEpoch.value
  const submittedForm = JSON.parse(JSON.stringify(form.value)) as PlanContentForm
  const payload = buildSavePayload(form.value, rawLessonPlan.value)
  const submittedSources = pendingActivitySources()
  const submitted = JSON.stringify(payload)
  const body = {
    plan_date: props.planDate,
    raw_lesson_plan: payload.raw_lesson_plan,
    adopted_content: payload.adopted_content,
    expected_config_version: props.context.config_version,
    ...(Object.keys(submittedSources).length
      ? { activity_sources: submittedSources }
      : {}),
  }
  locked.value = true
  phase.value = 'saving'
  try {
    const response = await apiPostWithStatus<DailyPlan>('/api/daily-plans', body)
    if (response.status === 200) {
      // Another writer already created the same day. Keep the local form and
      // server identity for an explicit compare/discard/resubmit decision;
      // never present the other version as this draft's successful save.
      enterExistingCreateConflict(
        response.data,
        '同日计划已在其他窗口创建：本地输入已保留，请比较服务端内容后选择放弃本地或基于最新版本重新提交。',
      )
      return { status: 'conflict', message: conflictNotice.value }
    }
    const created = response.data
    if (editEpoch.value === snapshotEpoch) {
      applyPlan(created, { preserveEditorKey: true, preserveInlineEdit: true })
    } else {
      // Late input during the create: keep the live form, adopt the server
      // baseline and backfill only submitted temporary identities.
      applyServerBaselineKeepingInput(created, submittedSources)
      applyServerIdentity(form.value, submittedForm, created.content.adopted_content)
      draftActive.value = false
      draftBaseline.value = null
      draftCreateUnknown.value = null
      conflict.value = null
      indeterminate.value = null
      errorText.value = ''
      phase.value = 'ready'
    }
    scheduleAutoShare(created)
    return { status: 'saved', version: created.current_content_version }
  } catch (err) {
    if (err instanceof ApiError) {
      if (err.code === 'CONFIG_VERSION_CONFLICT') {
        emit('refresh-context')
        errorText.value = '配置已更新：请重新读取当前日期状态后再保存，当前输入已保留'
        phase.value = 'save_failed'
        return { status: 'failed', message: errorText.value }
      }
      if (err.status === 0) {
        draftCreateUnknown.value = {
          planDate: props.planDate,
          submitted,
          submittedSources,
          submittedForm: JSON.parse(JSON.stringify(submittedForm)) as PlanContentForm,
          expectedConfigVersion: props.context.config_version,
          configConflict: false,
          latestConfigVersion: null,
          sentConfigVersion: null,
        }
        errorText.value = '创建结果待核对：请先读取同日计划，不会自动重发'
        phase.value = 'save_failed'
        return { status: 'indeterminate', message: err.message }
      }
      errorText.value = err.message
      phase.value = 'save_failed'
      return { status: 'failed', message: err.message }
    }
    draftCreateUnknown.value = {
      planDate: props.planDate,
      submitted,
      submittedSources,
      submittedForm: JSON.parse(JSON.stringify(submittedForm)) as PlanContentForm,
      expectedConfigVersion: props.context.config_version,
      configConflict: false,
      latestConfigVersion: null,
      sentConfigVersion: null,
    }
    errorText.value = '创建结果待核对：请先读取同日计划，不会自动重发'
    phase.value = 'save_failed'
    return { status: 'indeterminate', message: String(err) }
  } finally {
    locked.value = false
  }
}

async function performSave(options: SaveOptions = {}): Promise<SaveResult> {
  if (draftActive.value) return performCreate()
  if (!plan.value || !baseline.value) return { status: 'failed' }
  if (options.adoptReviewedSplit) {
    const flow = reviewedSplitDraft()
    if (flow) {
      const outcome = await adoptReviewedSplitDraft(flow)
      if (outcome === 'conflict') return { status: 'conflict' }
      if (outcome === 'indeterminate') {
        return { status: 'indeterminate', message: splitAdoptError.value || undefined }
      }
      if (outcome === 'adopted' && !dirty.value) {
        return { status: 'saved', version: plan.value.current_content_version }
      }
      // A fallback or additional edited columns continue with a normal save;
      // the reviewed split adoption already advanced the baseline when it ran.
    }
  }
  return performPlainSave()
}

async function performPlainSave(): Promise<SaveResult> {
  if (!plan.value || !baseline.value) return { status: 'failed' }
  const current = plan.value!
  const expectedVersion = current.current_content_version
  locked.value = true
  phase.value = 'saving'
  const snapshotEpoch = editEpoch.value
  const submittedForm = JSON.parse(JSON.stringify(form.value)) as PlanContentForm
  const payload = buildSavePayloadWithPristineSections(
    form.value,
    rawLessonPlan.value,
    current.content.adopted_content,
    Object.keys(librarySources.value),
  )
  const submittedSources = pendingActivitySources()
  // Unknown-result reconciliation compares the normalized form projection,
  // not the sparse-preserving wire body.
  const submitted = JSON.stringify(buildSavePayload(form.value, rawLessonPlan.value))
  const body = {
    expected_content_version: expectedVersion,
    raw_lesson_plan: payload.raw_lesson_plan,
    adopted_content: payload.adopted_content,
    ...(Object.keys(submittedSources).length
      ? { activity_sources: submittedSources }
      : {}),
  }
  try {
    const updated = await apiPatch<DailyPlan>(
      `/api/daily-plans/${pathSegment(current.id)}`,
      body,
    )
    if (editEpoch.value === snapshotEpoch) {
      applyPlan(updated, { preserveInlineEdit: true })
    } else {
      // Late input: never overwrite the live form; rebase and backfill IDs
      // only for objects still carrying the submitted temporary key.
      applyServerBaselineKeepingInput(updated, submittedSources)
      applyServerIdentity(form.value, submittedForm, updated.content.adopted_content)
      phase.value = 'ready'
    }
    conflict.value = null
    indeterminate.value = null
    scheduleAutoShare(updated)
    return { status: 'saved', version: updated.current_content_version }
  } catch (err) {
    if (err instanceof ApiError) {
      if (err.code === 'VERSION_CONFLICT' || err.status === 409) {
        await enterConflict(current.id, expectedVersion)
        return { status: 'conflict' }
      }
      if (err.status === 0) {
        await waitIndeterminate(current.id, expectedVersion, submitted)
        return { status: 'indeterminate', message: err.message }
      }
      errorText.value = err.message
      phase.value = 'save_failed'
      return { status: 'failed', message: err.message }
    }
    await waitIndeterminate(current.id, expectedVersion, submitted)
    return { status: 'indeterminate', message: String(err) }
  } finally {
    locked.value = false
  }
}

/**
 * Clear only this opened document.  It writes a normal new content version
 * (never deletes the plan, history or shared/confirmed data) and keeps the
 * existing save/conflict/failure path.
 */
async function clearCurrentPlan(): Promise<void> {
  clearConfirmOpen.value = false
  if (props.frozen || editDisabled.value) return
  if (layoutEditing.value || candidateOpen.value || candidateDraftActive.value) {
    ElMessage.warning('请先关闭当前编辑弹窗或候选，再清空本份内容')
    return
  }
  form.value = emptyContentForm()
  rawLessonPlan.value = ''
  reflectionMaterials.value = ''
  librarySources.value = {}
  otherGenerated.value = null
  touchEpoch()
  if (!plan.value && draftActive.value) {
    ElMessage.success('已清空本地草稿；保存后写入服务端')
    return
  }
  const outcome = await saveCurrent()
  if (outcome === 'saved') {
    ElMessage.success('已清空当前日计划并保存为新版本；历史版本、来源和其它日期不变')
  } else if (outcome === 'unchanged') {
    ElMessage.info('当前内容已经为空')
  } else {
    ElMessage.warning('清空内容已保留在编辑区，但保存未完成；请按页面提示处理后重试')
  }
}

async function manualSave(): Promise<void> {
  if (layoutEditing.value) {
    ElMessage.warning('请先确定或取消当前栏目的编辑，再保存日计划')
    return
  }
  const result = await saveCurrent({ adoptReviewedSplit: true })
  switch (result) {
    case 'saved':
      ElMessage.success('保存成功')
      break
    case 'unchanged':
      ElMessage.info('没有需要保存的修改')
      break
    case 'conflict':
      ElMessage.warning('内容版本冲突：本地编辑已保留，请选择处理方式')
      break
    case 'indeterminate':
      ElMessage.warning('保存结果待核对：请勿直接关闭，先核对服务端内容')
      break
    default:
      ElMessage.error(errorText.value || '保存失败，请检查后重试')
  }
}

// -- conflict resolution ------------------------------------------------------

async function discardLocal(): Promise<void> {
  let server = conflict.value?.server ?? null
  if (!server && plan.value) {
    try {
      server = await apiGet<DailyPlan>(`/api/daily-plans/${pathSegment(plan.value.id)}`)
    } catch (err) {
      errorText.value = err instanceof ApiError ? err.message : String(err)
      return
    }
  }
  if (server) {
    applyPlan(server)
    ElMessage.info('已放弃本地修改，载入服务端版本')
  }
}

async function reloadConflictServer(): Promise<void> {
  const state = conflict.value
  if (!state || !plan.value) return
  try {
    const latest = await apiGet<DailyPlan>(`/api/daily-plans/${pathSegment(plan.value.id)}`)
    conflict.value = { ...state, server: latest }
  } catch (err) {
    errorText.value = err instanceof ApiError ? err.message : String(err)
  }
}

async function resubmitWithLatest(): Promise<void> {
  const state = conflict.value
  const current = plan.value
  if (!state?.server || !current || locked.value) return
  await settleComposition()
  locked.value = true
  phase.value = 'saving'
  try {
    const payload = buildSavePayloadWithPristineSections(
      form.value,
      rawLessonPlan.value,
      current.content.adopted_content,
      Object.keys(librarySources.value),
    )
    const stripped = stripDeadIdentities(
      payload.adopted_content,
      state.server.content.adopted_content,
    )
    const updated = await apiPatch<DailyPlan>(
      `/api/daily-plans/${pathSegment(current.id)}`,
      withActivitySources({
        expected_content_version: state.server.current_content_version,
        raw_lesson_plan: payload.raw_lesson_plan,
        adopted_content: stripped,
      }),
    )
    applyPlan(updated)
    ElMessage.success('已基于服务端最新版本重新提交')
  } catch (err) {
    if (err instanceof ApiError && (err.code === 'VERSION_CONFLICT' || err.status === 409)) {
      // Another change arrived: compare again; never loop automatically.
      await enterConflict(current.id, state.server.current_content_version)
      ElMessage.warning('服务端版本再次变化：请重新比较后处理')
      return
    }
    errorText.value = err instanceof ApiError ? err.message : String(err)
    phase.value = 'conflict'
  } finally {
    locked.value = false
  }
}

function requestLatestConfig(): void {
  if (props.frozen) return
  errorText.value = '正在重新读取最新配置；不会发送新的创建请求'
  emit('refresh-context')
}

async function resubmitDraftCreate(): Promise<void> {
  const state = draftCreateUnknown.value
  if (!state || draftRecoveryBusy.value || locked.value || props.frozen) return
  const generation = ++draftReconcileSeq
  const contextVersion = props.context.config_version
  let sendVersion: number | null
  if (!state.configConflict) {
    sendVersion = state.expectedConfigVersion
  } else if (state.sentConfigVersion !== null) {
    // An explicit attempt under a new version returned unknown. Pin the
    // version that was actually sent; later context movement must not drift
    // until a fresh explicit CONFIG_VERSION_CONFLICT arrives.
    sendVersion = state.sentConfigVersion
  } else {
    if (!draftConfigReady(state)) {
      errorText.value =
        '最新配置尚未读取完成：原提交内容与当前输入仍保留，请点击“重新读取最新配置”，读取完成后再提交；不会自动重发'
      return
    }
    sendVersion = contextVersion
  }
  draftRecoveryBusy.value = true
  try {
    const submitted = submittedDraftPayload(state)
    const response = await apiPostWithStatus<DailyPlan>('/api/daily-plans', {
      plan_date: state.planDate,
      raw_lesson_plan: submitted.raw_lesson_plan,
      adopted_content: submitted.adopted_content,
      expected_config_version: sendVersion,
      ...(Object.keys(state.submittedSources).length
        ? { activity_sources: state.submittedSources }
        : {}),
    })
    if (generation !== draftReconcileSeq || draftCreateUnknown.value !== state) return
    if (response.status === 200) {
      // create-or-open returned an existing same-day record. It is this
      // attempt only when the actual saved draft matches the original
      // submission (server-issued ids ignored); otherwise compare explicitly.
      if (serverMatchesDraftSubmission(response.data, state)) {
        applyConfirmedDraft(response.data, state)
      } else {
        enterExistingCreateConflict(
          response.data,
          '同日计划已存在：原提交内容与当前输入均保留，请比较服务端内容后选择。',
        )
      }
      return
    }
    applyConfirmedDraft(response.data, state)
  } catch (err) {
    if (generation !== draftReconcileSeq || draftCreateUnknown.value !== state) return
    if (err instanceof ApiError && err.code === 'CONFIG_VERSION_CONFLICT') {
      const latest = err.details?.config_version
      draftCreateUnknown.value = {
        ...state,
        configConflict: true,
        latestConfigVersion: typeof latest === 'number' ? latest : null,
        sentConfigVersion: null,
      }
      emit('refresh-context')
      errorText.value =
        '配置已更新：原提交内容与当前输入仍保留；请点击“重新读取最新配置”，读取完成后再点击“按原提交内容重新创建”，不会自动重发'
    } else if (err instanceof ApiError) {
      if (err.status === 0) {
        if (state.configConflict) {
          draftCreateUnknown.value = { ...state, sentConfigVersion: sendVersion }
        }
        errorText.value =
          '恢复请求结果仍未确认：原提交与当前输入均保留，不会自动重发'
      } else {
        errorText.value = err.message
      }
    } else {
      if (state.configConflict) {
        draftCreateUnknown.value = { ...state, sentConfigVersion: sendVersion }
      }
      errorText.value =
        '恢复请求结果仍未确认：原提交与当前输入均保留，不会自动重发'
    }
  } finally {
    draftRecoveryBusy.value = false
  }
}

async function reconcileIndeterminate(): Promise<void> {
  const draftState = draftCreateUnknown.value
  if (draftState) {
    if (draftRecoveryBusy.value) return
    const generation = ++draftReconcileSeq
    try {
      const server = await apiGet<DailyPlan>(
        `/api/daily-plans/by-date?date=${encodeURIComponent(draftState.planDate)}`,
      )
      if (generation !== draftReconcileSeq || draftCreateUnknown.value !== draftState) return
      if (server.plan_date === draftState.planDate && serverMatchesDraftSubmission(server, draftState)) {
        applyConfirmedDraft(server, draftState)
        return
      }
      enterExistingCreateConflict(
        server,
        '同日计划已存在且内容与本次未确认的创建不同：本地输入已保留，请比较后选择。',
      )
    } catch (err) {
      if (generation !== draftReconcileSeq || draftCreateUnknown.value !== draftState) return
      if (err instanceof ApiError && err.status === 404) {
        errorText.value =
          '尚未查到同日计划：原始创建请求仍保留，不会自动重发；可使用“按原提交内容重新创建”'
        return
      }
      errorText.value =
        err instanceof ApiError ? err.message : `读取同日计划失败：${String(err)}`
    }
    return
  }
  const state = indeterminate.value
  if (!state) return
  try {
    const server = await apiGet<DailyPlan>(`/api/daily-plans/${pathSegment(state.planId)}`)
    const savedProjection = JSON.stringify(buildSavePayload(form.value, rawLessonPlan.value))
    const serverProjection = JSON.stringify(
      buildSavePayload(
        serverToForm(server.content.adopted_content),
        server.content.raw_lesson_plan ?? '',
      ),
    )
    if (
      savedProjection === state.submitted &&
      serverProjection === state.submitted &&
      server.current_content_version >= state.expectedVersion
    ) {
      // The submission actually committed: adopt it as the new baseline.
      applyPlan(server)
      ElMessage.success('已确认服务端保存了本次提交')
      return
    }
    // Cannot confirm identity: keep both sides and compare explicitly.
    conflict.value = { attemptedVersion: state.expectedVersion, server }
    phase.value = 'conflict'
  } catch (err) {
    errorText.value = err instanceof ApiError ? err.message : String(err)
  }
}

// -- structural edits ----------------------------------------------------------
//
// The live form wrappers stay for the selftest/real-page hooks, while the
// left-directory modal edits its own copy through the target-based helpers.

function addMorningGroupTo(target: PlanContentForm, kind: 'collective' | 'free_choice'): void {
  target.morning_games.push(
    markTemp({
      group_kind: kind,
      games: [],
      focus_guidance: '',
      shared_objectives: '',
      guidance_points: '',
    }),
  )
}

function removeMorningGroupFrom(target: PlanContentForm, index: number): void {
  target.morning_games.splice(index, 1)
}

function removeMorningGameFrom(target: PlanContentForm, groupIndex: number, gameIndex: number): void {
  target.morning_games[groupIndex]?.games.splice(gameIndex, 1)
}

function addMorningGameTo(target: PlanContentForm, groupIndex: number): void {
  target.morning_games[groupIndex].games.push(markTemp({ name: '' }))
}

function addPostGroupTo(target: PlanContentForm): void {
  target.post_group_games.push(
    markTemp({
      context_kind: 'area' as const,
      area: '',
      games: [],
      focus_guidance: '',
      objectives: '',
      guidance: '',
      support_strategy: '',
    }),
  )
}

function removePostGroupFrom(target: PlanContentForm, index: number): void {
  target.post_group_games.splice(index, 1)
}

function removePostGameFrom(target: PlanContentForm, groupIndex: number, gameIndex: number): void {
  target.post_group_games[groupIndex]?.games.splice(gameIndex, 1)
}

function addPostGameTo(target: PlanContentForm, groupIndex: number): void {
  target.post_group_games[groupIndex].games.push(markTemp({ name: '' }))
}

function addAfternoonGameTo(target: PlanContentForm): void {
  target.afternoon_outdoor.games.push(markTemp({ name: '' }))
}

function removeAfternoonGameFrom(target: PlanContentForm, gameIndex: number): void {
  target.afternoon_outdoor.games.splice(gameIndex, 1)
}

function addMorningGroup(kind: 'collective' | 'free_choice'): void {
  if (editDisabled.value) return
  touchEpoch()
  addMorningGroupTo(form.value, kind)
}

function removeMorningGroup(index: number): void {
  if (editDisabled.value) return
  touchEpoch()
  removeMorningGroupFrom(form.value, index)
}

function removeMorningGame(groupIndex: number, gameIndex: number): void {
  if (editDisabled.value) return
  touchEpoch()
  removeMorningGameFrom(form.value, groupIndex, gameIndex)
}

function addMorningGame(groupIndex: number): void {
  if (editDisabled.value) return
  touchEpoch()
  addMorningGameTo(form.value, groupIndex)
}

function addPostGroup(): void {
  if (editDisabled.value) return
  touchEpoch()
  addPostGroupTo(form.value)
}

function removePostGroup(index: number): void {
  if (editDisabled.value) return
  touchEpoch()
  removePostGroupFrom(form.value, index)
}

function removePostGame(groupIndex: number, gameIndex: number): void {
  if (editDisabled.value) return
  touchEpoch()
  removePostGameFrom(form.value, groupIndex, gameIndex)
}

function addPostGame(groupIndex: number): void {
  if (editDisabled.value) return
  touchEpoch()
  addPostGameTo(form.value, groupIndex)
}

function addAfternoonGame(): void {
  if (editDisabled.value) return
  touchEpoch()
  addAfternoonGameTo(form.value)
}

function removeAfternoonGame(gameIndex: number): void {
  if (editDisabled.value) return
  touchEpoch()
  removeAfternoonGameFrom(form.value, gameIndex)
}

// -- modal structural edits (independent copy only) ---------------------------

function layoutEditingReady(): boolean {
  return layoutEditing.value !== null && !editDisabled.value
}

function addLayoutMorningGroup(kind: 'collective' | 'free_choice'): void {
  if (!layoutEditingReady()) return
  addMorningGroupTo(layoutDraft.value.form, kind)
}

function removeLayoutMorningGroup(index: number): void {
  if (!layoutEditingReady()) return
  removeMorningGroupFrom(layoutDraft.value.form, index)
}

function removeLayoutMorningGame(groupIndex: number, gameIndex: number): void {
  if (!layoutEditingReady()) return
  removeMorningGameFrom(layoutDraft.value.form, groupIndex, gameIndex)
}

function addLayoutMorningGame(groupIndex: number): void {
  if (!layoutEditingReady()) return
  addMorningGameTo(layoutDraft.value.form, groupIndex)
}

function addLayoutPostGroup(): void {
  if (!layoutEditingReady()) return
  addPostGroupTo(layoutDraft.value.form)
}

function removeLayoutPostGroup(index: number): void {
  if (!layoutEditingReady()) return
  removePostGroupFrom(layoutDraft.value.form, index)
}

function removeLayoutPostGame(groupIndex: number, gameIndex: number): void {
  if (!layoutEditingReady()) return
  removePostGameFrom(layoutDraft.value.form, groupIndex, gameIndex)
}

function addLayoutPostGame(groupIndex: number): void {
  if (!layoutEditingReady()) return
  addPostGameTo(layoutDraft.value.form, groupIndex)
}

function addLayoutAfternoonGame(): void {
  if (!layoutEditingReady()) return
  addAfternoonGameTo(layoutDraft.value.form)
}

function removeLayoutAfternoonGame(gameIndex: number): void {
  if (!layoutEditingReady()) return
  removeAfternoonGameFrom(layoutDraft.value.form, gameIndex)
}

// -- AI integration (D2 W5) ----------------------------------------------------

const planGrade = computed<Grade>(() => (plan.value?.grade as Grade) ?? 'middle')
const classGrade = computed<Grade>(
  () => (props.context.class?.grade as Grade) ?? planGrade.value,
)
/** Live form content (including unsaved input) for the library compare panes. */
const libraryCurrentContent = computed<AdoptedContent>(() =>
  buildAdoptedContent(form.value),
)
const hasRaw = computed(() => rawLessonPlan.value.trim() !== '')
const hasProcess = computed(() => form.value.group_activity.process.trim() !== '')
/**
 * 拆分后（本计划存在拆分基准过程）目标／准备／重点／难点的编辑文本区加高：
 * 拆分结果通常远长于手工输入，固定两行会迫使教师频繁滚动核对。
 */
const splitApplied = computed(() => {
  const baseline = plan.value?.content.split_baseline?.group_activity_process
  return typeof baseline === 'string' && baseline.trim() !== ''
})
const splitFieldRows = computed(() => (splitApplied.value ? 6 : 2))

/**
 * 「生成一日活动反思」的前端门槛：当天各活动栏目先有内容，教师再只写一句
 * 活动情况或下一次想尝试的环节。banner/boards 仍决定是否具备生成依据；没有
 * 教师这一句时不发起，避免把原计划当成已经发生的课堂事实。
 */
const reflectionMissingBoard = computed<string>(() => {
  const groupsHaveContent = (
    groups: Array<{
      games: Array<{ name: string }>
      focus_guidance: string
      shared_objectives?: string
      guidance_points?: string
      objectives?: string
      guidance?: string
      support_strategy?: string
    }>,
  ): boolean =>
    groups.some(
      (group) =>
        group.games.some((game) => game.name.trim() !== '') ||
        group.focus_guidance.trim() !== '' ||
        (group.shared_objectives ?? '').trim() !== '' ||
        (group.guidance_points ?? '').trim() !== '' ||
        (group.objectives ?? '').trim() !== '' ||
        (group.guidance ?? '').trim() !== '' ||
        (group.support_strategy ?? '').trim() !== '',
    )
  if (
    form.value.morning_games.length === 0 ||
    !groupsHaveContent(form.value.morning_games)
  ) {
    return '晨间活动'
  }
  if (
    form.value.morning_talk.topic.trim() === '' &&
    form.value.morning_talk.questions.trim() === ''
  ) {
    return '晨间谈话'
  }
  const activity = form.value.group_activity
  if (
    activity.theme.trim() === '' &&
    activity.objectives.trim() === '' &&
    activity.preparation.trim() === '' &&
    activity.key_points.trim() === '' &&
    activity.difficult_points.trim() === '' &&
    activity.process.trim() === ''
  ) {
    return '集体活动'
  }
  if (
    form.value.post_group_games.length === 0 ||
    !groupsHaveContent(form.value.post_group_games)
  ) {
    return '活动后游戏'
  }
  const afternoon = form.value.afternoon_outdoor
  if (
    afternoon.area.trim() === '' &&
    !afternoon.games.some((game) => game.name.trim() !== '') &&
    afternoon.observation_focus.trim() === '' &&
    afternoon.objectives.trim() === '' &&
    afternoon.guidance.trim() === '' &&
    afternoon.support_strategy.trim() === ''
  ) {
    return '下午户外'
  }
  return ''
})
const reflectionGateReady = computed(() => reflectionMissingBoard.value === '')

/**
 * 2026-11-22: the continuous preview shows every stored morning group with
 * all of its subfields — the old focus-group hiding rule no longer decides
 * what the teacher can read; the Word focus selection stays a Word rule.
 */
/**
 * Evidence first: show the label the server actually issued for this plan;
 * the fixed business label is only the fallback when old data carries none.
 */
const morningExerciseLabel = computed(
  () => form.value.morning_exercise_label || MORNING_EXERCISE_LABEL,
)

/**
 * The one reading-process baseline: the frozen split process. A live split
 * flow that still owns the current group wins because its candidate has the
 * exact original process even before any adoption/save; otherwise the actual
 * saved split_baseline is authoritative. A stale flow from another plan or a
 * previously replaced split never supplies this baseline.
 */
const splitProcessBaseline = computed(() => {
  const currentPlan = plan.value
  if (!currentPlan) return ''
  const flow = splitFlow.value
  const stored = currentPlan.content.split_baseline?.group_activity_process
  const saved = typeof stored === 'string' && stored.trim() !== '' ? stored : ''
  if (
    flow
    && flow.autoFilled
    && !flow.historical
    && flow.planId === currentPlan.id
    && currentPlan.current_content_version >= flow.contentVersion
    && (
      flow.sourceRawLesson === undefined
      || (currentPlan.content.raw_lesson_plan ?? '') === flow.sourceRawLesson
    )
    && typeof flow.originalProcess === 'string'
    && flow.originalProcess.trim() !== ''
  ) {
    const source = flow.sourceGroup
    const group = form.value.group_activity
    // The live flow still owns the current group when its five non-process
    // fields match; a process edit/adaptation is exactly what the diff shows.
    const flowOwnsGroup = !!source
      && group.theme === source.theme
      && group.objectives === source.objectives
      && group.preparation === source.preparation
      && group.key_points === source.key_points
      && group.difficult_points === source.difficult_points
    const liveUnsaved = currentPlan.current_content_version === flow.contentVersion
    if (saved === '') {
      // A fresh split has no stored baseline yet. Use its exact source only
      // while it is still current; a stale/raw-changed flow must not become an
      // unrelated red baseline.
      return liveUnsaved || flowOwnsGroup ? flow.originalProcess : ''
    }
    // An actual adoption writes the server baseline; it stays authoritative
    // even if an older live flow is still in memory.
    if (flow.applied || flow.originalProcess === saved) return saved
    if (liveUnsaved || flowOwnsGroup) return flow.originalProcess
  }
  return saved
})

/**
 * 2026-12-09: when the live split flow owns the current process, the backend
 * process_change metadata identifies the exact replaced/inserted first-level
 * unit. Only that unit is red; numbering shifts and identical-text units are
 * not guessed from the text. A later teacher edit ends this display context.
 */
const splitProcessChange = computed<ProcessChangeMeta | null>(() => {
  const flow = splitFlow.value
  const currentPlan = plan.value
  if (!flow || flow.historical || flow.cancelled || !flow.processChange) return null
  if (!currentPlan || flow.planId !== currentPlan.id) return null
  if (
    flow.sourceRawLesson !== undefined
    && (currentPlan.content.raw_lesson_plan ?? '') !== flow.sourceRawLesson
  ) return null
  const source = flow.sourceGroup
  const group = form.value.group_activity
  const flowOwnsGroup = !!source
    && group.theme === source.theme
    && group.objectives === source.objectives
    && group.preparation === source.preparation
    && group.key_points === source.key_points
    && group.difficult_points === source.difficult_points
  if (!flowOwnsGroup) return null
  const expected = flow.process ?? flow.originalProcess
  return typeof expected === 'string' && group.process === expected
    ? flow.processChange
    : null
})

/**
 * 2026-12-09 single-process review: a ready adapt result waits in memory and is
 * shown through the one main process while the draft still holds the split
 * original. A local process edit, cancel or adoption ends this display context;
 * nothing is written to SQLite before the teacher's explicit decision.
 */
const activeReviewedProcess = computed<{
  flow: NonNullable<typeof splitFlow.value>
  text: string
} | null>(() => {
  const flow = splitFlow.value
  const currentPlan = plan.value
  if (!flow || !currentPlan || flow.status !== 'ready') return null
  if (!flow.autoFilled || flow.historical || flow.cancelled || flow.applied) return null
  if (flow.planId !== currentPlan.id) return null
  if (currentPlan.current_content_version < flow.contentVersion) return null
  if (flow.sourceRawLesson !== undefined) {
    if ((currentPlan.content.raw_lesson_plan ?? '') !== flow.sourceRawLesson) return null
    if (normalizeRaw(rawLessonPlan.value) !== normalizeRaw(flow.sourceRawLesson)) return null
  }
  if (librarySources.value.group_activity) return null
  if (typeof flow.process !== 'string' || !flow.process.trim()) return null
  if (typeof flow.originalProcess !== 'string' || !flow.originalProcess.trim()) return null
  const live = form.value.group_activity.process
  // The review text replaces the untouched split original, the same reviewed
  // text after an editor was opened, or the prior live process a linked
  // revision was started from.
  const wasReviewSource = flow.reviewSource !== undefined && live === flow.reviewSource
  if (live !== flow.originalProcess && live !== flow.process && !wasReviewSource) return null
  // Once the teacher has materialized the suggestion and edits it back to the
  // baseline, show their text, never silently re-apply the model result.
  if (
    flow.reviewTouched
    && live === flow.originalProcess
    && flow.process !== flow.originalProcess
  ) return null
  return { flow, text: flow.process }
})
/**
 * Only the CURRENT process is rendered; changed/inserted current segments are
 * red against the frozen split baseline. Deleted baseline text is never shown
 * inline, and a missing/equal baseline stays ordinary read-only text.
 */
const splitProcessSegments = computed(() => {
  const reviewed = activeReviewedProcess.value
  if (reviewed) {
    const before = reviewed.flow.originalProcess ?? ''
    const after = reviewed.text
    if (before === after) return [{ text: after, changed: false }]
    return reviewed.flow.processChange
      ? processChangeRedline(before, after, reviewed.flow.processChange)
      : processDisplayRedline(before, after)
  }
  const current = form.value.group_activity.process
  if (!current.trim()) return []
  const explicit = explicitProcessDisplay.value
  const activeExplicit = explicit
    && explicit.planId === plan.value?.id
    && explicit.process === current
    ? explicit
    : null
  const baseline = activeExplicit ? activeExplicit.baseline : splitProcessBaseline.value
  if (!baseline || baseline === current) return [{ text: current, changed: false }]
  return activeExplicit
    ? (activeExplicit.change
      ? processChangeRedline(baseline, current, activeExplicit.change)
      : processTargetRedline(baseline, current, activeExplicit.target))
    : splitProcessChange.value
      ? processChangeRedline(baseline, current, splitProcessChange.value)
      : processDisplayRedline(baseline, current)
})

const splitProcessHasChanges = computed(
  () => splitProcessSegments.value.some((segment) => segment.changed),
)

/**
 * The teacher opened the reviewed process and changed it back to the exact
 * split baseline. The model suggestion must not be counted as adopted.
 */
const splitReviewReverted = computed(() => {
  const flow = splitFlow.value
  if (!flow || flow.status !== 'ready' || !flow.reviewTouched || !flow.adaptNewRule) return false
  if (typeof flow.originalProcess !== 'string' || typeof flow.process !== 'string') return false
  if (flow.process === flow.originalProcess) return false
  return form.value.group_activity.process === flow.originalProcess
})

const splitRequirementNote = computed(() => {
  const flow = splitFlow.value
  if (!flow || flow.status !== 'ready' || flow.applied) return ''
  if (splitReviewReverted.value) {
    return '你已将过程改回拆分基准：本次适龄结果未生效，不能以适龄完成采用。可重新调整、手工修改或保存草稿。'
  }
  if (flow.requirementUnmet) {
    return '本次适龄结果未达标：必须新增或实际修改一个教学一级环节。请重新调整或手工修改；可先保存草稿。'
  }
  return ''
})

/**
 * After an explicit save/adoption, keep a visible warning while the live
 * process still equals the split baseline. It disappears as soon as the
 * teacher makes a real edit.
 */
const splitStillWithoutAdaptation = computed(() => {
  const flow = splitFlow.value
  if (!flow?.applied || !flow.savedWithoutAdaptation) return false
  const baseline = flow.originalProcess ?? ''
  return baseline.trim() !== '' && sameAdaptProcess(
    form.value.group_activity.process,
    baseline,
  )
})

/** Keep compact progress/actions only while the split result still needs them. */
const splitProcessStatusVisible = computed(() => {
  const flow = splitFlow.value
  const currentPlan = plan.value
  if (
    !flow
    || !currentPlan
    || !flow.autoFilled
    || flow.historical
    || flow.cancelled
    || flow.applied
    || flow.planId !== currentPlan.id
    || (
      flow.sourceRawLesson !== undefined
      && (currentPlan.content.raw_lesson_plan ?? '') !== flow.sourceRawLesson
    )
  ) return false
  if (flow.status === 'pending' || flow.status === 'failed' || flow.status === 'unknown') {
    return true
  }
  return flow.status === 'ready' && !flow.applied
})

const SPLIT_GROUP_KEYS = [
  'theme',
  'objectives',
  'preparation',
  'key_points',
  'difficult_points',
  'process',
] as const
type SplitGroupFields = Record<(typeof SPLIT_GROUP_KEYS)[number], string>

/** Compare the six business fields, not JSON key order or absent empties. */
function normalizeSplitGroup(value: unknown): SplitGroupFields | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const source = value as Record<string, unknown>
  const result = {} as SplitGroupFields
  for (const key of SPLIT_GROUP_KEYS) {
    const field = source[key]
    if (field !== undefined && typeof field !== 'string') return null
    result[key] = field ?? ''
  }
  return result
}
function sameSplitGroup(left: unknown, right: unknown): boolean {
  const a = normalizeSplitGroup(left)
  const b = normalizeSplitGroup(right)
  return !!a && !!b && SPLIT_GROUP_KEYS.every((key) => a[key] === b[key])
}

/**
 * The review may only act on the exact plan and source group it originated
 * from. The original server version is accepted even when its group is blank:
 * the auto-fill only exists in the local draft until the teacher saves. A
 * genuinely newer saved version is safe only when the server group is still
 * the same auto-fill (ordinary autosave/unrelated edit), never a real target
 * change.
 */
const splitReviewServerGroup = computed(() => {
  const content = plan.value?.content.adopted_content as
    | { group_activity?: Record<string, unknown> }
    | undefined
  return content?.group_activity ?? null
})

const splitReviewStale = computed(() => {
  const flow = splitFlow.value
  if (!flow || flow.status !== 'ready') return false
  if (!flow.autoFilled || flow.cancelled) return true
  if (!plan.value || plan.value.id !== flow.planId || !flow.sourceGroup) return true
  if (
    flow.sourceRawLesson !== undefined
    && (plan.value.content.raw_lesson_plan ?? '') !== flow.sourceRawLesson
  ) return true
  const originalProcess = flow.sourceGroup.process
  const liveProcess = form.value.group_activity.process
  const reviewProcess = flow.process ?? originalProcess
  // The single reading process may show the split original or the in-memory
  // review result; both are acceptable until a local process edit.
  const wasReviewSource = flow.reviewSource !== undefined && liveProcess === flow.reviewSource
  if (liveProcess !== originalProcess && liveProcess !== reviewProcess && !wasReviewSource) return true
  if (flow.adaptNewRule && flow.reviewTouched && liveProcess === originalProcess && reviewProcess !== originalProcess) return true
  if (!sameSplitGroup(form.value.group_activity, {
    ...flow.sourceGroup,
    process: liveProcess,
  })) return true
  const version = plan.value.current_content_version
  // The untouched v1 server body may legitimately have no group at all; the
  // split draft is local-only until adoption/save.
  if (version === flow.contentVersion) return false
  if (version < flow.contentVersion) return true
  if (sameSplitGroup(splitReviewServerGroup.value, flow.sourceGroup)) return false
  return !sameSplitGroup(splitReviewServerGroup.value, {
    ...flow.sourceGroup,
    process: reviewProcess,
  })
})

/**
 * A pending/ready split response still belongs to this plan when either the
 * business version is unchanged, or a newer saved version kept the exact split
 * auto-fill group and raw lesson (ordinary autosave, unrelated edits).
 */
function splitFlowSourceSafe(flow: NonNullable<typeof splitFlow.value>): boolean {
  if (!plan.value || plan.value.id !== flow.planId) return false
  if (
    flow.sourceRawLesson !== undefined
    && (plan.value.content.raw_lesson_plan ?? '') !== flow.sourceRawLesson
  ) return false
  if (
    flow.historical
    || plan.value.current_content_version === flow.contentVersion
    || plan.value.current_content_version < flow.contentVersion
  ) {
    return flow.historical || plan.value.current_content_version >= flow.contentVersion
  }
  return !!flow.sourceGroup
    && sameSplitGroup(splitReviewServerGroup.value, flow.sourceGroup)
}

/** Cancel rewrites only the process, so unrelated group edits stay safe. */
const splitCancelStale = computed(() => {
  const flow = splitFlow.value
  if (!flow || flow.status !== 'ready' || !flow.autoFilled || flow.cancelled) return true
  if (!plan.value || plan.value.id !== flow.planId || !flow.sourceGroup) return true
  if (
    flow.sourceRawLesson !== undefined
    && (plan.value.content.raw_lesson_plan ?? '') !== flow.sourceRawLesson
  ) return true
  const acceptable = [flow.sourceGroup.process]
  if (flow.process !== undefined) acceptable.push(flow.process)
  if (flow.reviewSource !== undefined) acceptable.push(flow.reviewSource)
  return !acceptable.includes(form.value.group_activity.process)
})

/** Document head line: class/grade from the plan (or the local context for a draft). */
const docMetaText = computed(() => {
  const className = plan.value?.class_name || props.context.class?.name || ''
  const grade = (plan.value?.grade ?? props.context.class?.grade) as string | undefined
  const gradeLabel = grade ? GRADE_LABELS[grade] ?? grade : ''
  const parts = [className ? `班级：${className}` : '', gradeLabel]
  if (plan.value && weekLabel.value) parts.push(weekLabel.value)
  return parts.filter(Boolean).join(' · ')
})

// #27: reflection owns its material/receipt workflow and shares AiTaskPanel's
// read-only progress. The saved plan is the original arrangement; only the
// teacher's implementation material describes what actually happened.
const REFLECTION_TASK_TYPE: TaskType = 'daily_reflection_generate'
const reflectionMaterials = ref('')

interface DailyUndoSnapshot {
  form: PlanContentForm
  raw: string
  materials: string
  sources: Partial<Record<LibrarySectionCode, ActivitySource>>
}
const dailyUndoStack: DailyUndoSnapshot[] = []
let dailyUndoApplying = false
let dailyUndoTimer: ReturnType<typeof setTimeout> | null = null
function captureDailyUndo(): DailyUndoSnapshot {
  return {
    form: cloneUndoDocument(form.value),
    raw: rawLessonPlan.value,
    materials: reflectionMaterials.value,
    sources: cloneUndoDocument(librarySources.value),
  }
}
let dailyUndoSnapshot = captureDailyUndo()
function resetDailyUndo(): void {
  if (dailyUndoTimer !== null) {
    clearTimeout(dailyUndoTimer)
    dailyUndoTimer = null
  }
  dailyUndoStack.length = 0
  dailyUndoSnapshot = captureDailyUndo()
}
function scheduleDailyUndoSnapshot(): void {
  if (dailyUndoApplying) return
  if (dailyUndoTimer !== null) clearTimeout(dailyUndoTimer)
  dailyUndoTimer = setTimeout(() => {
    dailyUndoTimer = null
    const next = captureDailyUndo()
    if (undoSnapshotEquals(dailyUndoSnapshot, next)) return
    dailyUndoStack.push(dailyUndoSnapshot)
    if (dailyUndoStack.length > 40) dailyUndoStack.shift()
    dailyUndoSnapshot = next
  }, 500)
}
async function undoDailyEdit(): Promise<void> {
  if (props.frozen || locked.value || phase.value === 'saving') return
  if (dailyUndoTimer !== null) {
    clearTimeout(dailyUndoTimer)
    dailyUndoTimer = null
    const next = captureDailyUndo()
    if (!undoSnapshotEquals(dailyUndoSnapshot, next)) {
      dailyUndoStack.push(dailyUndoSnapshot)
      dailyUndoSnapshot = next
    }
  }
  if (!dailyUndoStack.length) return
  const previous = dailyUndoStack.pop()
  if (!previous) return
  dailyUndoApplying = true
  form.value = cloneUndoDocument(previous.form)
  rawLessonPlan.value = previous.raw
  reflectionMaterials.value = previous.materials
  librarySources.value = cloneUndoDocument(previous.sources)
  dailyUndoSnapshot = captureDailyUndo()
  dailyUndoApplying = false
  touchEpoch()
  await nextTick()
  ElMessage.info('已撤销最近一次日计划编辑；文本框内仍使用原生撤销')
}
function onDailyUndoShortcut(): void {
  void undoDailyEdit()
}
/** Requirement typed in 修改指定内容 while the material editor is opened. */
const reflectionLayoutInstruction = ref('')
const reflectionTask = ref<AiTask | null>(null)
const reflectionBusy = ref(false)
const reflectionRequestActive = ref(false)
const reflectionError = ref('')
const reflectionQuerying = ref(false)
const reflectionFillBusy = ref(false)
const reflectionGenerated = ref<{ state: 'applied' | 'pending'; message: string; retryable?: boolean } | null>(null)
const reflectionHandledCandidates = new Set<string>()
interface ReflectionFillOrigin {
  requestId: string
  taskId: string | null
  planId: string
  planDate: string
  editorKey: string
  sessionEpoch: number
  profileId: string | null
  contentVersion: number
  editEpoch: number
  materials: string
  automatic: boolean
}
const reflectionFillOrigin = ref<ReflectionFillOrigin | null>(null)
const reflectionPending = ref<{
  requestId: string
  planId: string
  body: Record<string, unknown>
} | null>(null)

let editorAlive = true
let reflectionTaskEpoch = 0
let reflectionRefreshSeq = 0

/** The recovery button and its explanation share the same current eligibility. */
const reflectionFillBlockedReason = computed(() => {
  const origin = reflectionFillOrigin.value
  const task = reflectionTask.value
  if (reflectionGenerated.value?.retryable === false) return reflectionGenerated.value.message
  if (reflectionPending.value) return '提交结果尚未确认：请先查询原回执。'
  if (!origin || !task?.candidate_id || task.status !== 'succeeded') return '当前没有可填入的反思结果。'
  if (!plan.value || plan.value.id !== origin.planId || props.planDate !== origin.planDate
    || editorKey.value !== origin.editorKey || task.id !== origin.taskId
    || getSessionEpoch() !== origin.sessionEpoch
    || (props.context.profile?.id ?? null) !== origin.profileId) {
    return '当前页面与生成时不同：请返回原计划核对，或重新生成反思。'
  }
  if (plan.value.current_content_version !== origin.contentVersion) {
    return '当前计划已保存为新版本：原反思已保留，请重新生成反思。'
  }
  if (reflectionMaterials.value.trim() !== origin.materials) {
    return '活动实施材料已修改：请重新生成反思，或恢复本次生成时的材料后再填入。'
  }
  if (dirty.value) {
    return '当前草稿有未保存修改：请先处理或撤销修改；保存为新版本后需重新生成反思。'
  }
  if (layoutEditing.value) {
    return '栏目编辑弹窗有未确定的修改：请先确定或取消，再填入反思。'
  }
  if (reflectionFillBusy.value) return '正在读取反思结果，请稍候。'
  if (locked.value || props.frozen || composing.value || phase.value !== 'ready'
    || candidateOpen.value || candidateDraftActive.value || historyRestoreBlocked.value) {
    return '当前正在编辑或处理其他操作：请结束操作后再填入反思。'
  }
  return ''
})

function setReflectionTask(next: AiTask): void {
  const previous = reflectionTask.value
  if (
    !previous
    || previous.id !== next.id
    || previous.candidate_id !== next.candidate_id
    || previous.input_summary?.content_version
      !== next.input_summary?.content_version
  ) {
    reflectionTaskEpoch += 1
  }
  reflectionTask.value = next
  // A task replacement/refresh invalidates any older refresh still waiting.
  reflectionRefreshSeq += 1
}

function acceptReflectionTask(next: AiTask, requestId: string): void {
  setReflectionTask(next)
  const origin = reflectionFillOrigin.value
  if (origin?.requestId === requestId) origin.taskId = next.id
  // Seed the shared progress panel immediately, including an empty pending
  // response. It owns all status/progress polling; no second poller is added.
  aiTaskPanelRef.value?.observeReflectionTask?.(next)
  void onReflectionUpdated(next)
}

async function onReflectionUpdated(next: AiTask): Promise<void> {
  const current = reflectionTask.value
  if (!editorAlive || !current || !plan.value
    || next.id !== current.id || next.plan_id !== plan.value.id
    || next.task_type !== REFLECTION_TASK_TYPE
    || next.input_summary.content_version !== current.input_summary.content_version
    || next.input_summary.dependency_hash !== current.input_summary.dependency_hash
    || next.input_summary.target_grade !== current.input_summary.target_grade) return
  setReflectionTask(next)
  if (next.status === 'succeeded' && next.candidate_id) {
    await fillReflectionResult(next, true)
  }
}

/** Only a locally accepted, unchanged generation may fill the draft once. */
async function fillReflectionResult(task: AiTask, automatic: boolean): Promise<void> {
  const origin = reflectionFillOrigin.value
  const current = reflectionTask.value
  if (!editorAlive || !plan.value || !origin || !current || reflectionFillBusy.value
    || reflectionPending.value || task.status !== 'succeeded' || !task.candidate_id
    || origin.taskId !== task.id || current.id !== task.id
    || current.candidate_id !== task.candidate_id || task.plan_id !== origin.planId
    || task.task_type !== REFLECTION_TASK_TYPE) return
  const candidateKey = `${task.id}:${task.candidate_id}`
  if (automatic && reflectionHandledCandidates.has(candidateKey)) return
  if (automatic) reflectionHandledCandidates.add(candidateKey)
  const pending = (message: string, retryable = true) => { reflectionGenerated.value = { state: 'pending', message, retryable } }
  const pageMatches = () => editorAlive && plan.value?.id === origin.planId
    && props.planDate === origin.planDate && editorKey.value === origin.editorKey
    && getSessionEpoch() === origin.sessionEpoch
    && (props.context.profile?.id ?? null) === origin.profileId
    && reflectionFillOrigin.value?.requestId === origin.requestId
    && reflectionTask.value?.id === task.id
    && reflectionTask.value?.candidate_id === task.candidate_id
    && reflectionTask.value?.execution?.id === task.execution?.id
  const writable = () => !dirty.value && !locked.value && !props.frozen
    && !composing.value && phase.value === 'ready' && !candidateOpen.value
    && !candidateDraftActive.value && !historyRestoreBlocked.value
    && !layoutEditing.value
    && !reflectionPending.value
    && reflectionMaterials.value.trim() === origin.materials
  if (!pageMatches()) return
  if (!writable() || plan.value.current_content_version !== origin.contentVersion
    || automatic && (!origin.automatic || editEpoch.value !== origin.editEpoch)) {
    pending('反思已生成，但期间有新输入、版本或操作状态变化：原内容已保留。可核对后填入，或重新生成。')
    return
  }
  const epochAtRead = editEpoch.value
  reflectionFillBusy.value = true
  try {
    const detail = await apiGet<CandidateDetail>(
      `/api/daily-plans/${pathSegment(origin.planId)}/ai-candidates/${pathSegment(task.candidate_id)}`,
    )
    if (!pageMatches()) return
    if (!writable() || editEpoch.value !== epochAtRead
      || plan.value?.current_content_version !== origin.contentVersion) {
      pending('读取反思期间输入或页面状态已变化：未覆盖当前草稿，请核对后再填入。')
      return
    }
    if (detail.id !== task.candidate_id || detail.task_id !== task.id
      || detail.plan_id !== origin.planId || detail.task_type !== REFLECTION_TASK_TYPE
      || !task.execution?.id || detail.execution_id !== task.execution.id
      || detail.adoption_state !== 'eligible'
      || detail.source?.content_version !== origin.contentVersion
      || task.input_summary.content_version !== origin.contentVersion
      || detail.latest_content_version !== origin.contentVersion
      || detail.source?.dependency_hash !== task.input_summary.dependency_hash
      || detail.source?.target_grade !== task.input_summary.target_grade
      || detail.source?.source_excerpt?.implementation_materials !== origin.materials
      || !detail.available_targets?.includes('reflection')
      || typeof detail.raw_candidate?.reflection !== 'string'
      || !detail.raw_candidate.reflection.trim()) {
      pending('反思结果与本次任务或保存版本不一致：未填入草稿，请重新生成。', false)
      return
    }
    form.value.reflection = detail.raw_candidate.reflection
    editEpoch.value += 1
    // 2026-12-01: the successful reflection is the teacher's result now, not a
    // preview. Fill it, switch to 一日反思 and persist it as the plan's current
    // reflection. A failed save keeps the text in the draft for repair.
    focusLayoutSection('reflection')
    reflectionGenerated.value = {
      state: 'applied',
      message: '反思已生成，正在自动保存到今日一日反思…',
    }
    const outcome = await saveCurrent()
    if (!editorAlive) return
    if (outcome === 'saved' || outcome === 'unchanged') {
      reflectionGenerated.value = {
        state: 'applied',
        message: '反思已生成并保存到今日一日反思；已切换到该栏，可继续修改。',
      }
      ElMessage.success('反思已生成并保存到今日一日反思')
    } else {
      reflectionGenerated.value = {
        state: 'applied',
        message:
          '反思已填入今日一日反思，但自动保存未完成：内容仍在草稿中，请按保存提示处理后保存。',
      }
      ElMessage.warning('反思已填入今日一日反思，自动保存未完成，请手动保存')
    }
  } catch {
    if (pageMatches()) pending('反思结果读取失败：当前内容已保留，可再次读取并填入。')
  } finally {
    reflectionFillBusy.value = false
  }
}

async function fillPendingReflection(): Promise<void> {
  if (reflectionGenerated.value?.state !== 'pending' || !reflectionTask.value
    || reflectionFillBlockedReason.value) return
  await fillReflectionResult(reflectionTask.value, false)
}

function reflectionTaskMatches(
  task: AiTask,
  planId: string,
  body: Record<string, unknown>,
): boolean {
  return (
    task.plan_id === planId
    && task.task_type === REFLECTION_TASK_TYPE
    && task.input_summary?.content_version === body.expected_content_version
  )
}

interface CandidateOpenPin {
  planId: string
  taskId?: string
  taskEpoch?: number
  taskType?: TaskType
  contentVersion?: number | null
}

/**
 * Open a candidate only after the current body is safely saved (R10): a
 * failed/indeterminate save, a new input during the save or a close freeze
 * means no preview/adopt may start. The candidate preview then re-previews
 * with the real saved version before adopting.
 *
 * ``pin`` binds the later preview to the exact task/candidate/plan/type and
 * source generation observed when the teacher clicked. A task replaced while
 * the pre-open save is in flight can therefore never open its stale candidate.
 */
async function openCandidate(
  id: string,
  taskType?: string,
  force = false,
  pin?: CandidateOpenPin,
  targetSection: OtherSection | null = null,
): Promise<void> {
  if (pin && (!plan.value || plan.value.id !== pin.planId)) return
  if (
    pin
    && (pin.taskType !== undefined && taskType !== pin.taskType
      || pin.taskId !== undefined && reflectionTask.value?.id !== pin.taskId
      || pin.taskEpoch !== undefined && reflectionTaskEpoch !== pin.taskEpoch)
  ) {
    return
  }
  if (locked.value || props.frozen) {
    ElMessage.warning('窗口正在关闭或正在保存：暂不能打开候选')
    return
  }
  if (!plan.value) {
    ElMessage.warning('草稿尚未保存：请先保存并创建日计划后再使用候选')
    return
  }
  if (historyRestoreBlocked.value) {
    ElMessage.warning('历史恢复正在提交或结果待核对：暂不能打开候选')
    return
  }
  if (candidateDraftActive.value && !force) {
    ElMessage.warning('候选预览有未采用的编辑：请先处理当前候选')
    return
  }
  if (layoutEditing.value) {
    ElMessage.warning('栏目编辑弹窗有未确定的内容：请先确定或取消后再打开候选')
    return
  }
  const planAtStart = plan.value?.id ?? ''
  const epochAtStart = reflectionTaskEpoch
  const pinStillCurrent = (): boolean => {
    if (!pin) return true
    return (
      planAtStart === pin.planId
      && plan.value?.id === pin.planId
      && reflectionTaskEpoch === epochAtStart
      && (pin.taskEpoch === undefined || reflectionTaskEpoch === pin.taskEpoch)
      && (pin.taskId === undefined || reflectionTask.value?.id === pin.taskId)
      && (pin.taskId === undefined || reflectionTask.value?.candidate_id === id)
      && (pin.contentVersion == null
        || reflectionTask.value?.input_summary?.content_version
          === pin.contentVersion)
    )
  }
  const outcome = await saveCurrent()
  if (!editorAlive) return
  if (props.frozen || locked.value || plan.value?.id !== planAtStart) return
  if (!pinStillCurrent()) {
    ElMessage.warning('反思任务已更新：未打开旧候选，请重新打开当前候选')
    return
  }
  if (outcome !== 'saved' && outcome !== 'unchanged') {
    ElMessage.warning('正文未保存成功：请先处理保存结果再打开候选')
    return
  }
  await nextTick()
  if (!editorAlive) return
  if (props.frozen || dirty.value || plan.value?.id !== planAtStart) {
    ElMessage.warning('正文仍有未保存输入：请先保存后再打开候选')
    return
  }
  if (!pinStillCurrent()) {
    ElMessage.warning('反思任务已更新：未打开旧候选，请重新打开当前候选')
    return
  }
  candidateId.value = id
  candidateSection.value = targetSection
  candidateDirectAdopt.value = (
    (taskType === 'daily_process_adapt' && !splitFlow.value)
    || (taskType === 'daily_other_activities' && !!targetSection)
  )
  const targetedSection = taskType === 'daily_other_activities' && targetSection
    ? SECTION_AI.find((item) => item.key === targetSection)
    : null
  const inlineTarget = targetedSection
    ? sectionEls.value[targetedSection.layout] ?? null
    : null
  // Targeted 修改指定内容 for an activity board edits the candidate inline
  // beside that board; ordinary full generation keeps the independent review
  // dialog and its explicit comparison.
  candidateInline.value = candidateDirectAdopt.value && !!inlineTarget
  candidateInlineTarget.value = inlineTarget
  if (taskType === 'daily_lesson_split') focusLayoutSection('raw')
  else if (taskType === 'daily_other_activities' && targetSection) {
    if (targetedSection) focusLayoutSection(targetedSection.layout)
  } else if (taskType === REFLECTION_TASK_TYPE) focusLayoutSection('reflection')
  // The candidate is the next explicit step: close the task dialog so it can
  // never sit above an inline candidate and intercept 取消本次编辑/采用并保存.
  aiTaskDialogOpen.value = false
  tasksOpen.value = false
  candidateOpen.value = true
  // A new split candidate starts a fresh pre-adoption adapt chain; opening
  // another candidate must not cancel an already registered split relation.
  if (taskType === 'daily_lesson_split') {
    if (splitFlow.value && splitFlow.value.splitCandidateId !== id) {
      splitFlow.value = null
    }
    if (!splitFlow.value) {
      void reconstructSplitFlow(
        id,
        planAtStart,
        plan.value?.current_content_version ?? null,
      )
    }
  }
}

function otherCandidateVersion(detail: CandidateDetail): number | null {
  return detail.source?.content_version ?? detail.latest_content_version ?? null
}

function applyOtherGeneratedCandidate(
  detail: CandidateDetail,
  boards: OtherBoardName[],
  targetSection: OtherSection | null,
): void {
  const targets = targetSection
    ? detail.available_targets.filter((target) => target === targetSection)
    : detail.available_targets
  const result = applyOtherCandidateToForm(
    form.value,
    detail.raw_candidate,
    targets,
  )
  form.value = result.form
  // The fill is a real local edit: invalidate any older save/adopt ordering
  // and leave the normal dirty/expected-version save path in charge.
  editEpoch.value += 1
  otherGenerated.value = {
    candidateId: detail.id,
    taskId: detail.task_id,
    contentVersion: otherCandidateVersion(detail) ?? 0,
    boards: result.appliedBoards,
    targetSection,
    state: 'applied',
    message: '已填入当前草稿，可直接核对、修改并保存；未另存候选版本。',
  }
  const labels = result.appliedBoards
    .map((board) => {
      if (board === 'morning_games') return '晨间游戏'
      if (board === 'morning_talk') return '晨间谈话'
      if (board === 'post_group_games') return '集体活动后游戏'
      return '下午户外活动'
    })
    .join('、')
  ElMessage.success(`已填入${labels || '生成内容'}；请核对后保存`)
}

/**
 * A live-watched other-activities task succeeded. Fill the current draft only
 * when the exact execution's source version and the live form are unchanged;
 * otherwise keep the generated candidate for an explicit recovery click.
 */
async function onOtherGenerated(task: AiTask): Promise<void> {
  if (
    otherFillBusy.value ||
    !plan.value ||
    task.plan_id !== plan.value.id ||
    task.task_type !== 'daily_other_activities' ||
    !task.candidate_id
  ) {
    return
  }
  const planId = plan.value.id
  const targetSection = task.input_summary.target_section ?? null
  const editorKeyAtStart = editorKey.value
  const sessionEpochAtStart = getSessionEpoch()
  const contentVersionAtStart = plan.value.current_content_version
  otherFillBusy.value = true
  try {
    const detail = await apiGet<CandidateDetail>(
      `/api/daily-plans/${pathSegment(planId)}/ai-candidates/${pathSegment(task.candidate_id)}`,
    )
    if (!editorAlive || !plan.value) return
    if (
      plan.value.id !== planId ||
      editorKey.value !== editorKeyAtStart ||
      getSessionEpoch() !== sessionEpochAtStart
    ) {
      return
    }
    if (plan.value.current_content_version !== contentVersionAtStart) {
      otherGenerated.value = {
        candidateId: detail.id,
        taskId: detail.task_id,
        contentVersion: contentVersionAtStart,
        boards: [],
        state: 'pending',
        message:
          '读取生成结果期间计划版本已变化：未自动覆盖，请核对当前草稿后重新生成或手动填写。',
      }
      return
    }
    if (
      detail.task_type !== 'daily_other_activities' ||
      detail.plan_id !== planId ||
      detail.task_id !== task.id ||
      detail.id !== task.candidate_id ||
      (task.execution?.id !== undefined &&
        task.execution?.id !== null &&
        detail.execution_id !== task.execution.id) ||
      detail.adoption_state !== 'eligible'
    ) {
      otherGenerated.value = {
        candidateId: detail.id,
        taskId: detail.task_id,
        contentVersion: otherCandidateVersion(detail) ?? 0,
        boards: [],
        state: 'pending',
        message: '生成结果已失效或不属于当前计划：未填入草稿，请重新生成。',
      }
      return
    }
    const availableTargets = targetSection
      ? detail.available_targets.filter((target) => target === targetSection)
      : detail.available_targets
    const boards = otherBoardsProvided(
      detail.raw_candidate,
      availableTargets,
    )
    if (boards.length === 0) {
      otherGenerated.value = {
        candidateId: detail.id,
        taskId: detail.task_id,
        contentVersion: otherCandidateVersion(detail) ?? 0,
        boards: [],
        state: 'pending',
        message: '本次没有生成可填入的活动板块：当前草稿保持不变。',
      }
      return
    }
    const sourceVersion = otherCandidateVersion(detail)
    if (
      sourceVersion === null ||
      sourceVersion !== plan.value.current_content_version ||
      task.input_summary.content_version !== sourceVersion
    ) {
      otherGenerated.value = {
        candidateId: detail.id,
        taskId: detail.task_id,
        contentVersion: sourceVersion ?? 0,
        boards,
        state: 'pending',
        message:
          '生成所依据的保存版本与当前计划不一致：未自动覆盖，请核对后重新生成或手动填入。',
      }
      return
    }
    const safe =
      !dirty.value &&
      !locked.value &&
      !props.frozen &&
      !candidateOpen.value &&
      !candidateDraftActive.value &&
      !historyRestoreBlocked.value &&
      !layoutEditing.value
    if (!safe) {
      otherGenerated.value = {
        candidateId: detail.id,
        taskId: detail.task_id,
        contentVersion: sourceVersion,
        boards,
        state: 'pending',
        message:
          '生成已完成，但当前草稿有未保存编辑或正在处理其它操作：未自动覆盖。可核对后显式填入。',
      }
      return
    }
    applyOtherGeneratedCandidate(detail, boards, targetSection)
  } catch (err) {
    if (!editorAlive) return
    otherGenerated.value = {
      candidateId: task.candidate_id,
      taskId: task.id,
      contentVersion: task.input_summary.content_version ?? 0,
      boards: [],
      state: 'pending',
      message:
        err instanceof ApiError
          ? `生成结果读取失败：${err.message}`
          : '生成结果读取失败：当前草稿保持不变。',
    }
  } finally {
    otherFillBusy.value = false
  }
}

/** Explicit recovery: never silently overwrite a newer edit. */
async function fillPendingOtherGenerated(): Promise<void> {
  const pending = otherGenerated.value
  if (!pending || pending.state !== 'pending' || otherFillBusy.value) return
  if (!plan.value || !pending.candidateId) return
  if (dirty.value) {
    ElMessage.warning(
      '当前草稿有未保存编辑：请先保存或撤销编辑，再填入生成结果，避免覆盖。',
    )
    return
  }
  if (
    locked.value ||
    props.frozen ||
    candidateOpen.value ||
    candidateDraftActive.value ||
    historyRestoreBlocked.value ||
    layoutEditing.value
  ) {
    ElMessage.warning('当前正在处理其它操作：暂不能填入生成结果')
    return
  }
  const planId = plan.value.id
  const epochAtStart = editEpoch.value
  const editorKeyAtStart = editorKey.value
  const sessionEpochAtStart = getSessionEpoch()
  const contentVersionAtStart = plan.value.current_content_version
  const profileIdAtStart = props.context.profile?.id ?? null
  otherFillBusy.value = true
  try {
    const detail = await apiGet<CandidateDetail>(
      `/api/daily-plans/${pathSegment(planId)}/ai-candidates/${pathSegment(pending.candidateId)}`,
    )
    if (!editorAlive || !plan.value) return
    if (
      plan.value.id !== planId ||
      editorKey.value !== editorKeyAtStart ||
      editEpoch.value !== epochAtStart ||
      getSessionEpoch() !== sessionEpochAtStart ||
      (props.context.profile?.id ?? null) !== profileIdAtStart ||
      plan.value.current_content_version !== contentVersionAtStart
    ) {
      ElMessage.warning(
        '读取生成结果期间当前页面、输入或版本已变化：未填入草稿，原输入已保留',
      )
      return
    }
    // Re-check every live write guard after the await: the teacher may have
    // typed, started a save, opened a candidate or frozen the window while the
    // candidate detail request was in flight.
    if (
      dirty.value ||
      locked.value ||
      props.frozen ||
      candidateOpen.value ||
      candidateDraftActive.value ||
      historyRestoreBlocked.value ||
      layoutEditing.value
    ) {
      ElMessage.warning(
        '读取生成结果期间当前草稿或操作状态已变化：未填入草稿，原输入已保留',
      )
      return
    }
    if (
      detail.task_type !== 'daily_other_activities' ||
      detail.plan_id !== planId ||
      detail.id !== pending.candidateId ||
      detail.task_id !== pending.taskId ||
      detail.adoption_state !== 'eligible' ||
      otherCandidateVersion(detail) !== contentVersionAtStart
    ) {
      ElMessage.warning('生成结果已失效：未填入草稿，请重新生成')
      return
    }
    const boards = otherBoardsProvided(
      detail.raw_candidate,
      detail.available_targets,
    )
    if (boards.length === 0) {
      ElMessage.warning('本次没有可填入的活动板块')
      return
    }
    applyOtherGeneratedCandidate(detail, boards, pending.targetSection ?? null)
  } catch (err) {
    ElMessage.warning(
      err instanceof ApiError
        ? `生成结果读取失败：${err.message}`
        : '生成结果读取失败：当前草稿保持不变。',
    )
  } finally {
    otherFillBusy.value = false
  }
}

function reflectionStatusText(): string {
  if (reflectionPending.value) {
    return '反思任务提交结果尚未确定：当前反思与已保存版本保持不变，不会自动重发。'
  }
  const task = reflectionTask.value
  if (!task) return ''
  if (reflectionGenerated.value?.state === 'pending') {
    return reflectionFillBlockedReason.value || reflectionGenerated.value.message
  }
  if (reflectionGenerated.value) return reflectionGenerated.value.message
  if (task.status === 'succeeded' && task.candidate_id) {
    return '反思已生成，正在读取结果。'
  }
  if (task.status === 'failed') {
    return '反思生成失败：当前反思与已保存版本已保留；自动重试一次后仍未成功，可在右下角手动重试。'
  }
  if (task.status === 'cancelled') return '反思生成已取消：当前反思与已保存版本已保留。'
  if (task.status === 'outcome_unknown') {
    return '反思生成结果未知：当前反思与已保存版本已保留，未自动重发；可查询原任务。'
  }
  return '正在生成反思；任务阶段与回执可在右下角或“任务”入口查看；完成后直接保存到今日一日反思并切换到该栏。'
}

async function submitReflectionBody(
  planId: string,
  requestId: string,
  body: Record<string, unknown>,
  preservePending = false,
): Promise<void> {
  reflectionRequestActive.value = true
  try {
    const created = await apiPost<AiTask>(
      `/api/daily-plans/${pathSegment(planId)}/ai-tasks`,
      body,
    )
    if (!editorAlive || !plan.value || plan.value.id !== planId) return
    if (reflectionPending.value && reflectionPending.value.requestId !== requestId) {
      return
    }
    if (!reflectionTaskMatches(created, planId, body)) {
      if (reflectionFillOrigin.value?.requestId === requestId) reflectionFillOrigin.value.automatic = false
      reflectionPending.value = { requestId, planId, body }
      reflectionError.value =
        '反思任务回执与当前计划、任务类型或保存版本不一致：已保留原请求，请查询原回执核对'
      return
    }
    reflectionPending.value = null
    acceptReflectionTask(created, requestId)
    reflectionError.value = ''
  } catch (err) {
    if (isIndeterminate(err)) {
      if (reflectionFillOrigin.value?.requestId === requestId) reflectionFillOrigin.value.automatic = false
      reflectionPending.value = { requestId, planId, body }
      reflectionError.value = preservePending
        ? '原请求仍未确认：同键重试失败，已保留原票据；请查询原回执或再次重试'
        : '反思任务提交结果未知：已保留原请求，当前反思与已保存版本未改变；请查询或按同一请求重试。'
      return
    }
    if (preservePending && reflectionPending.value?.requestId === requestId) {
      reflectionError.value =
        '原请求仍未确认：同键重试失败，已保留原票据；请查询原回执或再次重试'
      return
    }
    reflectionPending.value = null
    reflectionError.value =
      err instanceof ApiError ? err.message : `发起反思任务失败：${String(err)}`
  } finally {
    reflectionRequestActive.value = false
  }
}

async function createReflectionTask(instruction = ''): Promise<void> {
  if (reflectionBusy.value || reflectionFillBusy.value || reflectionPending.value) return
  if (locked.value || props.frozen) {
    reflectionError.value = '窗口正在关闭：未发起反思任务'
    return
  }
  if (!plan.value) {
    reflectionError.value = '草稿尚未保存：请先保存并创建日计划后再生成反思'
    return
  }
  const materials = reflectionMaterials.value.trim()
  if (materials === '') {
    reflectionError.value = '请先写一句今日活动情况或调整设想：没有教师输入时不生成，避免把未观察的内容当作事实'
    return
  }
  const planAtStart = plan.value.id
  reflectionBusy.value = true
  reflectionError.value = ''
  try {
    const outcome = await saveCurrent()
    if (!editorAlive || plan.value?.id !== planAtStart) return
    if (outcome !== 'saved' && outcome !== 'unchanged') {
      reflectionError.value = '正文未保存成功：未发起反思任务，请先处理保存结果'
      return
    }
    await nextTick()
    if (!editorAlive || props.frozen || dirty.value || plan.value?.id !== planAtStart) {
      reflectionError.value = '正文仍有未保存输入或窗口正在关闭：未发起反思任务'
      return
    }
    const requestId = crypto.randomUUID()
    reflectionGenerated.value = null
    reflectionFillOrigin.value = {
      requestId, taskId: null, planId: planAtStart, planDate: props.planDate,
      editorKey: editorKey.value, sessionEpoch: getSessionEpoch(),
      profileId: props.context.profile?.id ?? null,
      contentVersion: plan.value.current_content_version, editEpoch: editEpoch.value,
      materials, automatic: true,
    }
    const body = {
      request_id: requestId,
      task_type: REFLECTION_TASK_TYPE,
      expected_content_version: plan.value.current_content_version,
      target_grade: planGrade.value,
      implementation_materials: materials,
      ...(instruction.trim() ? { revision_instruction: instruction.trim() } : {}),
    }
    await submitReflectionBody(planAtStart, requestId, body)
  } finally {
    reflectionBusy.value = false
  }
}

async function refreshReflectionTask(): Promise<void> {
  const task = reflectionTask.value
  const planId = plan.value?.id
  if (!task || !planId || reflectionQuerying.value) return
  const seq = ++reflectionRefreshSeq
  reflectionQuerying.value = true
  reflectionError.value = ''
  try {
    const next = await apiGet<AiTask>(`/api/local/ai/tasks/${pathSegment(task.id)}`)
    if (seq !== reflectionRefreshSeq) return
    if (!plan.value || plan.value.id !== planId) return
    if (reflectionTask.value?.id !== task.id) return
    if (
      next.id !== task.id
      || next.plan_id !== planId
      || next.task_type !== REFLECTION_TASK_TYPE
      || next.input_summary?.content_version
        !== task.input_summary?.content_version
    ) {
      reflectionError.value =
        '刷新回执与当前反思任务、计划、类型或保存版本不一致：未替换当前候选'
      return
    }
    await onReflectionUpdated(next)
  } catch (err) {
    if (seq !== reflectionRefreshSeq) return
    reflectionError.value =
      err instanceof ApiError ? err.message : `读取反思任务失败：${String(err)}`
  } finally {
    reflectionQuerying.value = false
  }
}

async function queryReflectionCreate(): Promise<void> {
  const pending = reflectionPending.value
  if (!pending || !plan.value || reflectionQuerying.value) return
  reflectionQuerying.value = true
  try {
    const query = await queryAiReceipt(pending.requestId)
    if (reflectionPending.value?.requestId !== pending.requestId) return
    if (!plan.value || plan.value.id !== pending.planId) {
      reflectionError.value =
        '原请求属于另一份日计划：已保留原票据，请回到原计划核对'
      return
    }
    if (query.state === 'found' && query.result) {
      const result = query.result as unknown as AiTask
      if (reflectionTaskMatches(result, pending.planId, pending.body)) {
        reflectionPending.value = null
        acceptReflectionTask(result, pending.requestId)
        reflectionError.value = ''
        return
      }
      reflectionError.value =
        '原回执与当前计划、任务类型或保存版本不一致：已保留原票据，请核对'
      return
    }
    reflectionError.value = receiptMessage(query)
  } finally {
    reflectionQuerying.value = false
  }
}

async function resubmitReflectionCreate(): Promise<void> {
  const pending = reflectionPending.value
  if (!pending || reflectionBusy.value || reflectionQuerying.value) return
  if (!plan.value) return
  if (plan.value.id !== pending.planId) {
    reflectionError.value =
      '原请求属于另一份日计划：已保留原票据，请回到原计划核对'
    return
  }
  reflectionBusy.value = true
  reflectionError.value = ''
  try {
    await submitReflectionBody(
      pending.planId,
      pending.requestId,
      pending.body,
      true,
    )
  } finally {
    reflectionBusy.value = false
  }
}

function openReflectionCandidate(): void {
  const task = reflectionTask.value
  if (
    !task?.candidate_id
    || !plan.value
    || task.plan_id !== plan.value.id
    || task.task_type !== REFLECTION_TASK_TYPE
  ) {
    return
  }
  void openCandidate(task.candidate_id, REFLECTION_TASK_TYPE, false, {
    planId: plan.value.id,
    taskId: task.id,
    taskEpoch: reflectionTaskEpoch,
    taskType: REFLECTION_TASK_TYPE,
    contentVersion: task.input_summary?.content_version ?? null,
  })
}

/** Closing the inline card ends this local candidate edit (zero writes). */
function onCandidateOpen(value: boolean): void {
  candidateOpen.value = value
  if (value) return
  candidateId.value = ''
  candidateSection.value = null
  candidateDirectAdopt.value = false
  candidateDraftActive.value = false
}

function onCandidateDraft(active: boolean): void {
  candidateDraftActive.value = active
}

/**
 * Open the history dialog only after the current body is safely saved
 * (spec §3.1). The same saveCurrent/settle path handles IME, failure,
 * indeterminate and late input; the dialog never opens over a dirty body.
 */
async function openHistory(): Promise<void> {
  if (locked.value || props.frozen) {
    ElMessage.warning('窗口正在关闭或正在保存：暂不能打开历史')
    return
  }
  if (!plan.value) {
    ElMessage.warning('草稿尚未保存：请先保存并创建日计划后再打开历史')
    return
  }
  if (historyRestoreBlocked.value) {
    ElMessage.warning('历史恢复正在提交或结果待核对：暂不能打开历史')
    return
  }
  if (candidateDraftActive.value || candidateOpen.value) {
    ElMessage.warning('候选预览有未采用的编辑：请先处理当前候选')
    return
  }
  if (layoutEditing.value) {
    ElMessage.warning('栏目编辑弹窗有未确定的内容：请先确定或取消后再打开历史')
    return
  }
  const planAtStart = plan.value?.id ?? ''
  const outcome = await saveCurrent()
  if (!editorAlive) return
  if (props.frozen || locked.value || plan.value?.id !== planAtStart) return
  if (outcome !== 'saved' && outcome !== 'unchanged') {
    ElMessage.warning('正文未保存成功：请先处理保存结果再打开历史')
    return
  }
  await nextTick()
  if (!editorAlive) return
  if (props.frozen || dirty.value || plan.value?.id !== planAtStart) {
    ElMessage.warning('正文仍有未保存输入：请先保存后再打开历史')
    return
  }
  historyOpen.value = true
}

/**
 * The restore has already committed on the server. Keep the editor protected
 * until the current plan has been re-read. A later server version, a changed
 * edit epoch or a failed read never silently overwrites the live input; the
 * existing conflict comparison becomes the explicit refresh path.
 */
async function onHistoryRestored(
  result: HistoryRestoreResult,
  epochAtPreview: number,
): Promise<void> {
  historySettling.value = true
  const targetPlan = result.plan_id
  try {
    if (!plan.value || plan.value.id !== targetPlan) return
    const server = await apiGet<DailyPlan>(`/api/daily-plans/${pathSegment(targetPlan)}`)
    if (!editorAlive) return
    if (!plan.value || plan.value.id !== targetPlan) return
    if (server.current_content_version !== result.content_version) {
      conflict.value = {
        attemptedVersion: result.before_content_version,
        server,
      }
      conflictNotice.value =
        `恢复已保存为 v${result.content_version}，但服务端已有更新：` +
        '当前编辑区未被覆盖，请比较后选择刷新或重新提交。'
      phase.value = 'conflict'
      return
    }
    if (editEpoch.value === epochAtPreview) {
      applyPlan(server)
      ElMessage.success(
        `已从 v${result.source_content_version} 恢复并保存为 v${result.content_version}`,
      )
    } else {
      conflict.value = {
        attemptedVersion: result.before_content_version,
        server,
      }
      conflictNotice.value =
        '恢复已保存，但当前编辑区已有更新：已保留输入，未自动改写正文；' +
        '请比较服务端内容后选择处理方式。'
      phase.value = 'conflict'
    }
  } catch (err) {
    if (!editorAlive) return
    conflict.value = plan.value
      ? { attemptedVersion: result.before_content_version, server: null }
      : null
    conflictNotice.value =
      '恢复已保存，但读取当前版本失败：请重新读取服务端版本后再处理，未自动改写正文。'
    errorText.value = err instanceof ApiError ? err.message : String(err)
    phase.value = 'conflict'
  } finally {
    historySettling.value = false
  }
}

/** A definite stale/version conflict from history; preserve the body and show
 * the existing comparison instead of letting the dialog write anything. */
async function onHistoryStale(message: string): Promise<void> {
  historyOpen.value = false
  const current = plan.value
  if (!current) return
  let server: DailyPlan | null = null
  try {
    server = await apiGet<DailyPlan>(`/api/daily-plans/${pathSegment(current.id)}`)
  } catch {
    server = null
  }
  if (!editorAlive || !plan.value || plan.value.id !== current.id) return
  conflict.value = { attemptedVersion: current.current_content_version, server }
  conflictNotice.value =
    message || '历史操作期间服务端内容已更新：已保留当前编辑区，请比较后刷新。'
  phase.value = 'conflict'
}

function captureEpoch(): number {
  return editEpoch.value
}

function openGuidance(taskType?: TaskType): void {
  if (taskType) {
    emit('open-settings', taskType)
    return
  }
  goSettings()
}

/** Fill the split candidate into the live draft without saving a version. */
async function autoFillSplitCandidate(
  task: AiTask,
  version: number,
): Promise<boolean> {
  const guard = splitStartGuard.value
  if (
    !plan.value
    || !guard
    || guard.planId !== plan.value.id
    || guard.version !== version
    || plan.value.id !== task.plan_id
    || props.frozen
    || locked.value
    || layoutEditing.value
    || candidateOpen.value
    || candidateDraftActive.value
    || historyOpen.value
    || historyRestoreBlocked.value
    || indeterminate.value
    || conflict.value
    || editEpoch.value !== guard.epoch
    || contentProjection(form.value) !== guard.content
  ) return false
  const planAtStart = plan.value
  try {
    const detail = await apiGet<CandidateDetail>(
      `/api/daily-plans/${pathSegment(task.plan_id)}/ai-candidates/${pathSegment(task.candidate_id!)}`,
    )
    if (
      !editorAlive
      || !plan.value
      || plan.value.id !== planAtStart.id
      || plan.value.current_content_version !== version
      || editEpoch.value !== guard.epoch
      || contentProjection(form.value) !== guard.content
      || detail.id !== task.candidate_id
      || detail.task_id !== task.id
      || detail.plan_id !== task.plan_id
      || detail.task_type !== 'daily_lesson_split'
      || (detail.source.content_version !== null
        && detail.source.content_version !== version)
    ) return false
    const split = splitEditFromRaw(detail.raw_candidate)
    const sourceGroup = {
      theme: split.theme,
      objectives: split.objectives,
      preparation: split.preparation,
      key_points: split.key_points,
      difficult_points: split.difficult_points,
      process: split.process,
    }
    form.value = {
      ...form.value,
      group_activity: { ...sourceGroup },
    }
    editEpoch.value += 1
    if (splitFlow.value?.splitCandidateId === task.candidate_id) {
      splitFlow.value = {
        ...splitFlow.value,
        autoFilled: true,
        originalProcess: split.process,
        sourceGroup,
        message: '拆分结果已自动填入集体活动草稿；正在按拆分原过程生成适龄修改…',
      }
    }
    await nextTick()
    focusLayoutSection('group')
    ElMessage.success('拆分结果已自动填入集体活动；尚未保存业务版本')
    return true
  } catch {
    return false
  }
}

/** New live split: open its candidate and start one pre-adoption adapt task. */
async function onSplitGenerated(task: AiTask): Promise<void> {
  if (
    !plan.value
    || task.plan_id !== plan.value.id
    || task.task_type !== 'daily_lesson_split'
    || task.status !== 'succeeded'
    || !task.candidate_id
  ) return
  const currentPlan = plan.value
  if (
    splitFlow.value?.splitTaskId === task.id
    && splitFlow.value.splitCandidateId === task.candidate_id
  ) return
  const version = task.input_summary.content_version
  if (version === null || version !== currentPlan.current_content_version) {
    splitFlow.value = {
      splitTaskId: task.id,
      splitCandidateId: task.candidate_id,
      planId: currentPlan.id,
      contentVersion: version ?? currentPlan.current_content_version,
      targetGrade: planGrade.value,
      status: 'failed',
      message: '拆分生成后计划已保存新版本：未自动适龄，请重新发起拆分。',
    }
    return
  }
  const grade = task.input_summary.target_grade
  if (grade !== 'small' && grade !== 'middle' && grade !== 'large') return
  splitFlow.value = {
    splitTaskId: task.id,
    splitCandidateId: task.candidate_id,
    planId: currentPlan.id,
    contentVersion: version,
    targetGrade: grade,
    sourceRawLesson: currentPlan.content.raw_lesson_plan ?? '',
    status: 'pending',
    message: '正在按拆分原过程自动生成适龄过程…',
  }
  const autoFilled = await autoFillSplitCandidate(task, version)
  if (!splitFlow.value || splitFlow.value.splitTaskId !== task.id) return
  if (!autoFilled) {
    splitFlow.value = {
      ...splitFlow.value,
      message: '拆分结果已生成；当前已有新编辑或页面状态变化，未自动覆盖当前草稿。',
    }
    focusLayoutSection('group')
  }
  // The split candidate is never written to the plan; the inline review only
  // fills the live draft and the normal save/version guards stay in charge.
  const isCurrent = (): boolean =>
    editorAlive
    && !!plan.value
    && plan.value.id === currentPlan.id
    && plan.value.current_content_version === version
    && !props.frozen
    && !locked.value
    && !layoutEditing.value
    && !candidateDraftActive.value
    && !historyOpen.value
    && !historyRestoreBlocked.value
  const accepted = await aiTaskPanelRef.value?.continueAfterSplit?.(
    {
      planId: currentPlan.id,
      contentVersion: version,
      targetGrade: grade,
      sourceCandidateId: task.candidate_id,
    },
    isCurrent,
  )
  if (!splitFlow.value || splitFlow.value.splitTaskId !== task.id) return
  if (!accepted) {
    splitFlow.value = {
      ...splitFlow.value,
      status: 'failed',
      message: '拆分结果已保留，但自动适龄未发起成功；可查看任务与回执，或显式重试。',
    }
    return
  }
  splitFlow.value = {
    ...splitFlow.value,
    adaptTaskId: accepted.id,
    status: 'pending',
    message: '正在按拆分原过程自动生成适龄过程…',
  }
  await onAdaptUpdated(accepted)
}

let splitAdaptLoadSeq = 0
let splitFlowReconstructSeq = 0
let splitReviseBusy = false

/** Rebuild the split review from the persisted task relationship, not a live ref. */
async function reconstructSplitFlow(
  splitCandidateId: string,
  planId: string,
  currentVersion: number | null,
): Promise<void> {
  const seq = ++splitFlowReconstructSeq
  try {
    const collected: AiTask[] = []
    let cursor: string | null = null
    do {
      const url: string = `/api/local/ai/tasks?plan_id=${encodeURIComponent(planId)}&limit=100${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ''}`
      const page: { items: AiTask[]; next_cursor: string | null } =
        await apiGet<{ items: AiTask[]; next_cursor: string | null }>(url)
      collected.push(...page.items)
      cursor = page.next_cursor
    } while (cursor)
    if (seq !== splitFlowReconstructSeq) return
    if (!editorAlive || !plan.value || plan.value.id !== planId) return
    const linked = collected
      .filter((task) => task.task_type === 'daily_process_adapt'
        && task.input_summary.source_split_candidate_id === splitCandidateId
        && task.plan_id === planId)
      .sort((left, right) => (right.created_at ?? '').localeCompare(left.created_at ?? ''))[0]
    if (!linked) return
    if (splitFlow.value?.splitCandidateId === splitCandidateId) return
    const linkedVersion = linked.input_summary.source_split_content_version ?? currentVersion
    const linkedGrade = linked.input_summary.source_split_target_grade
    splitFlow.value = {
      splitTaskId: linked.id,
      splitCandidateId,
      planId,
      contentVersion: linkedVersion ?? currentVersion ?? 0,
      targetGrade:
        linkedGrade === 'small' || linkedGrade === 'middle' || linkedGrade === 'large'
          ? linkedGrade
          : planGrade.value,
      adaptTaskId: linked.id,
      status: 'pending',
      historical: linkedVersion !== plan.value.current_content_version,
      message: '正在读取已登记的拆分适龄关系…',
    }
    await onAdaptUpdated(linked)
  } catch {
    // A missing/unreadable history relationship simply leaves the split
    // candidate viewable with its original process; it never starts a task.
  }
}

/**
 * Fill one teacher-initiated generic process adaptation into the live draft.
 * It is deliberately local-only: the normal save/version guards remain in
 * charge, and a changed draft or record relationship keeps the candidate for
 * explicit review instead of overwriting newer input.
 */
async function fillGenericAdaptCandidate(task: AiTask): Promise<void> {
  const origin = genericAdaptAuto.value
  if (
    !origin
    || origin.taskId !== task.id
    || !plan.value
    || plan.value.id !== origin.planId
    || task.task_type !== 'daily_process_adapt'
    || task.status !== 'succeeded'
    || !task.candidate_id
    || genericAdaptHandled.has(task.id)
  ) return
  genericAdaptHandled.add(task.id)
  const planId = origin.planId
  const editorKeyAtStart = editorKey.value
  const sessionEpochAtStart = getSessionEpoch()
  const safeToFill = (): boolean =>
    editorAlive
    && !!plan.value
    && plan.value.id === planId
    && plan.value.current_content_version === origin.version
    && editorKey.value === editorKeyAtStart
    && getSessionEpoch() === sessionEpochAtStart
    && editEpoch.value === origin.epoch
    && contentProjection(form.value) === origin.content
    && !dirty.value
    && !locked.value
    && !props.frozen
    && phase.value === 'ready'
    && !layoutEditing.value
    && !candidateOpen.value
    && !candidateDraftActive.value
    && !historyRestoreBlocked.value
  if (!safeToFill()) {
    if (plan.value?.id === planId) {
      ElMessage.warning(
        '生成已完成，但期间有新输入、版本或页面状态变化：未自动覆盖当前草稿，可查看候选后手动采用',
      )
    }
    genericAdaptAuto.value = null
    return
  }
  genericAdaptFillBusy.value = true
  try {
    const detail = await apiGet<CandidateDetail>(
      `/api/daily-plans/${pathSegment(planId)}/ai-candidates/${pathSegment(task.candidate_id)}`,
    )
    if (!safeToFill() || !plan.value) return
    if (
      detail.task_type !== 'daily_process_adapt'
      || detail.plan_id !== planId
      || detail.id !== task.candidate_id
      || detail.task_id !== task.id
      || (task.execution?.id !== undefined
        && task.execution?.id !== null
        && detail.execution_id !== task.execution.id)
      || detail.adoption_state !== 'eligible'
      || (detail.source.content_version !== null
        && detail.source.content_version !== origin.version)
      || adaptEditFromRaw(detail.raw_candidate).trim() === ''
    ) {
      ElMessage.warning('生成结果与本次修改或保存版本不一致：未填入草稿，请重新生成')
      genericAdaptAuto.value = null
      return
    }
    const nextProcess = adaptEditFromRaw(detail.raw_candidate)
    const change = candidateProcessChange(detail)
    const excerpt = detail.source.source_excerpt
    const revision = typeof excerpt.revision_instruction === 'string'
      ? excerpt.revision_instruction
      : ''
    const sourceProcess = typeof excerpt.process === 'string' ? excerpt.process : ''
    const adaptProtocol = candidateAdaptProtocol(detail)
    const adaptNewRule = adaptProtocol === 'stage_v3'
    const baseline = candidateAdaptBaseline(detail)
    const requirementUnmet = adaptNewRule
      && adaptRequirementUnmet(nextProcess, baseline)
    const explicit = parseProcessRevisionInstruction(revision)
    if (change) {
      explicitProcessDisplay.value = sourceProcess.trim() !== ''
        ? {
            planId,
            process: nextProcess,
            baseline: sourceProcess,
            target: processTargetFromChange(change),
            change,
          }
        : null
    } else {
      explicitProcessDisplay.value = explicit && sourceProcess.trim() !== ''
        ? {
            planId,
            process: nextProcess,
            baseline: sourceProcess,
            target: explicit.target,
            change: null,
          }
        : null
    }
    const noChange = change?.operation === 'no_change'
    const sameProcess = form.value.group_activity.process === nextProcess
    if (!(noChange && sameProcess)) {
      form.value = {
        ...form.value,
        group_activity: {
          ...form.value.group_activity,
          process: nextProcess,
        },
      }
      editEpoch.value += 1
    }
    focusLayoutSection('group')
    genericAdaptAuto.value = null
    if (requirementUnmet) {
      ElMessage.warning(
        '本次适龄结果未达标：必须新增或实际修改一个教学一级环节。当前过程已保留；可保存草稿、重新调整或手工修改。',
      )
    } else if (noChange) {
      ElMessage.info('模型判断当前过程已适合目标年级：无需调整，整个过程保留')
    } else {
      ElMessage.success('修改结果已自动填入集体活动草稿；请核对后保存')
    }
  } catch (err) {
    if (!editorAlive) return
    ElMessage.warning(
      err instanceof ApiError
        ? `生成结果读取失败：${err.message}；当前草稿未覆盖`
        : '生成结果读取失败：当前草稿未覆盖',
    )
  } finally {
    genericAdaptFillBusy.value = false
  }
}

/** An adapt task accepted by this page; only the one bound to the live split
 * candidate may populate the split review, and only after receipt validation. */
async function onAdaptUpdated(task: AiTask): Promise<void> {
  if (!splitFlow.value) {
    await fillGenericAdaptCandidate(task)
    return
  }
  const flow = splitFlow.value
  // The split draft is already adopted/saved; a late linked adapt result must
  // not reopen its review or report a stale source failure.
  if (flow?.applied) return
  if (
    !flow
    || task.task_type !== 'daily_process_adapt'
    || task.plan_id !== flow.planId
    || (flow.adaptTaskId !== undefined && task.id !== flow.adaptTaskId)
    || (flow.adaptTaskId === undefined
      && task.input_summary.source_split_candidate_id !== flow.splitCandidateId)
    || (flow.adaptTaskId === undefined && task.status === 'succeeded' && !task.candidate_id)
  ) return
  if (!flow.historical && !splitFlowSourceSafe(flow)) {
    splitFlow.value = {
      ...flow,
      status: 'failed',
      message: '计划内容已保存新版本或原教案已变化：未把旧拆分候选的适龄结果填入，请重新拆分。',
    }
    return
  }
  if (flow.adaptTaskId === undefined) {
    splitFlow.value = { ...flow, adaptTaskId: task.id }
  }
  if (task.status === 'outcome_unknown') {
    splitFlow.value = {
      ...splitFlow.value!,
      status: 'unknown',
      message: '适龄提交结果未知：拆分结果已保留，不会自动重发；请查询原任务或显式重试。',
    }
    return
  }
  if (task.status === 'failed' || task.status === 'cancelled' || task.status === 'paused') {
    splitFlow.value = {
      ...splitFlow.value!,
      status: 'failed',
      message: '适龄生成未完成：拆分结果已保留，可按原拆分采用或显式重试。',
    }
    return
  }
  if (task.status !== 'succeeded' || !task.candidate_id) {
    splitFlow.value = {
      ...splitFlow.value!,
      status: 'pending',
      message: '正在按拆分原过程自动生成适龄过程…',
    }
    return
  }
  const flowAtStart = splitFlow.value
  if (!flowAtStart || flowAtStart.splitCandidateId === '') return
  const seq = ++splitAdaptLoadSeq
  try {
    const detail = await apiGet<CandidateDetail>(
      `/api/daily-plans/${pathSegment(task.plan_id)}/ai-candidates/${pathSegment(task.candidate_id)}`,
    )
    if (seq !== splitAdaptLoadSeq) return
    if (!editorAlive || !plan.value || plan.value.id !== task.plan_id) return
    const current = splitFlow.value
    if (
      !current
      || current.planId !== task.plan_id
      || current.adaptTaskId !== task.id
      || detail.task_type !== 'daily_process_adapt'
      || detail.plan_id !== task.plan_id
      || detail.task_id !== task.id
      || detail.id !== task.candidate_id
      || (!current.historical
        && detail.source.content_version !== null
        && detail.source.content_version !== current.contentVersion)
      || (task.execution?.id !== undefined
        && task.execution?.id !== null
        && detail.execution_id !== task.execution.id)
    ) return
    const sourceCandidate =
      detail.source.dependencies.source_split_candidate_id
      ?? detail.source.source_excerpt.source_split_candidate_id
    const process = adaptEditFromRaw(detail.raw_candidate)
    const processChange = candidateProcessChange(detail)
    const adaptProtocol = candidateAdaptProtocol(detail)
    const adaptNewRule = adaptProtocol === 'stage_v3'
    const baseline = candidateAdaptBaseline(detail) || current.originalProcess || ''
    const requirementUnmet = adaptNewRule
      && adaptRequirementUnmet(process, baseline)
    if (
      sourceCandidate !== current.splitCandidateId
      || process.trim() === ''
    ) {
      splitFlow.value = {
        ...current,
        status: 'failed',
        message: '适龄结果与本次拆分候选不一致：未自动填入，拆分结果仍保留。',
      }
      return
    }
    if (processChange) splitExplicitDisplay.value = null
    splitFlow.value = {
      ...current,
      status: 'ready',
      process,
      processChange: processChange ?? null,
      adaptCandidateId: detail.id,
      adaptProtocol,
      adaptNewRule,
      requirementUnmet,
      savedWithoutAdaptation: false,
      message: requirementUnmet
        ? '本次适龄结果未达标：必须新增或实际修改一个教学一级环节。请重新调整或手工修改；可先保存草稿。'
        : processChange?.operation === 'no_change'
          ? '无需调整：当前过程已适合目标年级。'
          : '已按拆分原过程自动接续一次适龄调整；请核对后点击「同意修改」。',
    }
    // 2026-12-09: the reviewed result is shown in the split status as a
    // read-only preview. The live draft keeps the split original until the
    // teacher explicitly clicks 同意修改; a mid-wait edit is never overwritten.
  } catch (err) {
    if (seq !== splitAdaptLoadSeq) return
    const current = splitFlow.value
    if (!current || current.adaptTaskId !== task.id) return
    splitFlow.value = {
      ...current,
      status: 'failed',
      message: err instanceof ApiError
        ? `适龄结果读取失败：${err.message}；拆分结果仍保留。`
        : '适龄结果读取失败：拆分结果仍保留，可显式重试。',
    }
  }
}

async function querySplitAdaptTask(): Promise<void> {
  const flow = splitFlow.value
  if (!flow || !flow.adaptTaskId) {
    if (flow) {
      splitFlow.value = {
        ...flow,
        message: '原适龄提交没有可查询的任务号：请在 AI 任务与历史中先查询原回执，不能直接新建请求。',
      }
    }
    return
  }
  try {
    const task = await apiGet<AiTask>(
      `/api/local/ai/tasks/${pathSegment(flow.adaptTaskId)}`,
    )
    if (
      !editorAlive
      || !splitFlow.value
      || splitFlow.value.splitCandidateId !== flow.splitCandidateId
      || task.id !== flow.adaptTaskId
      || task.task_type !== 'daily_process_adapt'
      || task.plan_id !== flow.planId
    ) return
    await onAdaptUpdated(task)
  } catch (err) {
    if (splitFlow.value?.splitCandidateId !== flow.splitCandidateId) return
    splitFlow.value = {
      ...splitFlow.value,
      message: err instanceof ApiError
        ? `适龄任务查询失败：${err.message}；未新建请求。`
        : '适龄任务查询失败：未新建请求，请稍后重试查询。',
    }
  }
}

async function retrySplitAdapt(): Promise<void> {
  const flow = splitFlow.value
  if (!flow || !plan.value || flow.status === 'pending') return
  if (flow.status === 'unknown') {
    await querySplitAdaptTask()
    return
  }
  if (flow.historical) {
    splitFlow.value = {
      ...flow,
      message: '这是已保存的历史适龄结果，不能从当前拆分候选直接新建请求；请回到原任务记录处理。',
    }
    return
  }
  if (
    plan.value.id !== flow.planId
    || plan.value.current_content_version !== flow.contentVersion
  ) {
    splitFlow.value = {
      ...flow,
      status: 'failed',
      message: '当前计划已保存新版本：不能沿用旧拆分候选自动适龄，请重新拆分。',
    }
    return
  }
  splitExplicitDisplay.value = null
  splitFlow.value = {
    ...flow,
    status: 'pending',
    adaptTaskId: undefined,
    adaptCandidateId: undefined,
    adaptProtocol: '',
    adaptNewRule: false,
    process: undefined,
    processChange: null,
    requirementUnmet: false,
    reviewTouched: false,
    savedWithoutAdaptation: false,
    reviewSource: flow.process ?? form.value.group_activity.process,
    message: '正在重新按拆分原过程生成适龄过程…',
  }
  const isCurrent = (): boolean =>
    editorAlive
    && !!plan.value
    && plan.value.id === flow.planId
    && plan.value.current_content_version === flow.contentVersion
    && !props.frozen
    && !locked.value
    && !layoutEditing.value
    && !candidateDraftActive.value
    && !historyOpen.value
    && !historyRestoreBlocked.value
  const accepted = await aiTaskPanelRef.value?.continueAfterSplit?.(
    {
      planId: flow.planId,
      contentVersion: flow.contentVersion,
      targetGrade: flow.targetGrade,
      sourceCandidateId: flow.splitCandidateId,
    },
    isCurrent,
  )
  if (!accepted) {
    if (splitFlow.value?.splitTaskId === flow.splitTaskId) {
      splitFlow.value = {
        ...splitFlow.value,
        status: 'failed',
        message: '适龄重试未发起成功：拆分结果仍保留，可查询原任务或稍后重试。',
      }
    }
    return
  }
  splitFlow.value = {
    ...splitFlow.value!,
    adaptTaskId: accepted.id,
    status: 'pending',
  }
  await onAdaptUpdated(accepted)
}

/**
 * 修改指定内容 in the pre-acceptance split workflow starts a genuinely linked
 * adapt task from the same unsaved split candidate plus the teacher's typed
 * instruction.  It never edits the draft or starts a generic duplicate task;
 * the resulting candidate replaces only the right-hand comparison.
 */
async function reviseSplitAdaptInline(instruction: string): Promise<void> {
  const flow = splitFlow.value
  if (
    !flow
    || flow.status !== 'ready'
    || !flow.autoFilled
    || flow.cancelled
    || flow.applied
    || splitReviseBusy
    || !plan.value
    || plan.value.id !== flow.planId
    || plan.value.current_content_version !== flow.contentVersion
  ) {
    ElMessage.warning('当前拆分适龄结果不可修改：请等待原任务或先采用/取消本次适龄修改')
    return
  }
  if (!instruction.trim()) {
    ElMessage.warning('请填写具体修改要求')
    return
  }
  const explicit = parseProcessRevisionInstruction(instruction)
  splitReviseBusy = true
  try {
    const isCurrent = (): boolean =>
      editorAlive
      && !!plan.value
      && plan.value.id === flow.planId
      && plan.value.current_content_version === flow.contentVersion
      && splitFlow.value?.splitCandidateId === flow.splitCandidateId
      && !props.frozen
      && !locked.value
      && !layoutEditing.value
      && !candidateDraftActive.value
      && !historyOpen.value
      && !historyRestoreBlocked.value
    const accepted = await aiTaskPanelRef.value?.continueAfterSplit?.(
      {
        planId: flow.planId,
        contentVersion: flow.contentVersion,
        targetGrade: flow.targetGrade,
        sourceCandidateId: flow.splitCandidateId,
        revisionInstruction: instruction.trim(),
      },
      isCurrent,
    )
    if (!accepted) {
      ElMessage.warning('修改任务未发起：请处理已有任务或检查 AI 配置后重试')
      return
    }
    const current = splitFlow.value
    if (!current || current.splitCandidateId !== flow.splitCandidateId) return
    splitExplicitDisplay.value = explicit
      ? {
          planId: flow.planId,
          splitCandidateId: flow.splitCandidateId,
          baseline: flow.originalProcess ?? form.value.group_activity.process,
          target: explicit.target,
        }
      : null
    splitFlow.value = {
      ...current,
      adaptTaskId: accepted.id,
      adaptCandidateId: undefined,
      adaptProtocol: '',
      adaptNewRule: false,
      status: 'pending',
      reviewSource: current.process ?? form.value.group_activity.process,
      message: '正在按原拆分基准应用修改要求…',
    }
    await onAdaptUpdated(accepted)
  } finally {
    splitReviseBusy = false
  }
}

function splitEditedCandidate(flow: NonNullable<typeof splitFlow.value>): Record<string, unknown> | null {
  if (!flow.sourceGroup || !flow.process) return null
  return {
    group_activity: { ...flow.sourceGroup, process: flow.process },
  }
}

/**
 * The draft that came from a live split candidate and has not yet been saved
 * through its preview-adoption/adopt flow. Only an explicit 保存 or ending a
 * direct inline edit passes ``adoptReviewedSplit``; candidate/history/AI/leave
 * pre-saves never adopt on their own.
 */
function reviewedSplitDraft(): NonNullable<typeof splitFlow.value> | null {
  const flow = splitFlow.value
  const current = plan.value
  if (!flow || !current || draftActive.value) return null
  if (!flow.autoFilled || flow.historical || flow.cancelled || flow.applied) return null
  if (flow.adoptionBlocked || splitAdoptPending.value || splitAdoptBusy.value) return null
  if (flow.planId !== current.id) return null
  // A background plain save may already have advanced the plan; the split
  // input is still the same raw lesson, so an explicit save can adopt at the
  // newer version. Never adopt a draft older than the observed current version.
  if (current.current_content_version < flow.contentVersion) return null
  if (
    flow.sourceRawLesson !== undefined
    && (
      (current.content.raw_lesson_plan ?? '') !== flow.sourceRawLesson
      || normalizeRaw(rawLessonPlan.value) !== normalizeRaw(flow.sourceRawLesson)
    )
  ) return null
  if (!flow.sourceGroup) return null
  // A library import replaced the collective activity; keep its own provenance.
  if (librarySources.value.group_activity) return null
  return flow
}

function formSplitGroup(): SplitGroupFields {
  const group = form.value.group_activity
  return {
    theme: group.theme,
    objectives: group.objectives,
    preparation: group.preparation,
    key_points: group.key_points,
    difficult_points: group.difficult_points,
    process: group.process,
  }
}

function reviewedGroup(): SplitGroupFields {
  const group = formSplitGroup()
  const reviewed = activeReviewedProcess.value
  // Save exactly the process the teacher sees in the single reading block.
  return { ...group, process: reviewed ? reviewed.text : group.process }
}

/** A candidate-level adoption failure: the teacher's text still saves plainly. */
function reviewedSplitAdoptionFallback(
  flow: NonNullable<typeof splitFlow.value>,
  message: string,
  block = false,
): 'fallback' {
  if (block) flow.adoptionBlocked = true
  splitAdoptError.value = message
  ElMessage.warning(message)
  return 'fallback'
}

/**
 * Adopt the original split candidate with the teacher's current complete six
 * fields. The comparison is re-taken if the teacher types while it is in
 * flight, so the adopt never commits a snapshot they no longer see. Other
 * sections stay live; the caller then performs a plain save for them.
 */
async function adoptReviewedSplitDraft(
  flow: NonNullable<typeof splitFlow.value>,
): Promise<'adopted' | 'fallback' | 'conflict' | 'indeterminate'> {
  if (!plan.value || plan.value.id !== flow.planId) return 'fallback'
  const planId = flow.planId
  const candidateId = flow.splitCandidateId
  splitAdoptError.value = ''
  for (let attempt = 0; attempt < 2; attempt += 1) {
    const expectedVersion = plan.value.current_content_version
    const formGroup = formSplitGroup()
    const group = reviewedGroup()
    const edited = { group_activity: { ...group } }
    const epochBefore = editEpoch.value
    splitAdoptBusy.value = true
    try {
      const preview = await apiPost<AdoptionPreview>(
        `/api/daily-plans/${pathSegment(planId)}/ai-candidates/${pathSegment(candidateId)}/preview-adoption`,
        {
          expected_content_version: expectedVersion,
          selected_targets: ['group_activity'],
          edited_candidate: edited,
        },
      )
      if (!editorAlive || !plan.value || plan.value.id !== planId) return 'fallback'
      if (plan.value.current_content_version !== expectedVersion) {
        await enterConflict(planId, expectedVersion)
        return 'conflict'
      }
      if (
        editEpoch.value !== epochBefore
        || !sameSplitGroup(form.value.group_activity, formGroup)
      ) {
        // The teacher typed during the comparison; prefer their newer text and
        // take one fresh comparison, never the stale snapshot.
        continue
      }
      return await submitReviewedSplitAdoption(flow, {
        planId,
        candidateId,
        expectedVersion,
        token: preview.preview_token,
        edited,
        epochAtAdopt: epochBefore,
      })
    } catch (err) {
      return await handleReviewedSplitPreviewError(flow, err, planId, expectedVersion)
    } finally {
      splitAdoptBusy.value = false
    }
  }
  return reviewedSplitAdoptionFallback(flow,
    '采用前输入仍在变化：本次按普通保存处理，可再次保存以建立拆分基准。')
}

async function submitReviewedSplitAdoption(
  flow: NonNullable<typeof splitFlow.value>,
  reviewed: {
    planId: string
    candidateId: string
    expectedVersion: number
    token: string
    edited: Record<string, unknown>
    epochAtAdopt: number
  },
): Promise<'adopted' | 'fallback' | 'conflict' | 'indeterminate'> {
  const pending: SplitAdoptPending = {
    requestId: crypto.randomUUID(),
    planId: reviewed.planId,
    candidateId: reviewed.candidateId,
    expectedVersion: reviewed.expectedVersion,
    token: reviewed.token,
    edited: reviewed.edited,
    epochAtAdopt: reviewed.epochAtAdopt,
    reviewKind: 'draft',
  }
  splitAdoptPending.value = pending
  try {
    const result = await apiPost<AdoptionResult>(
      `/api/daily-plans/${pathSegment(pending.planId)}/ai-candidates/${pathSegment(pending.candidateId)}/adopt`,
      {
        request_id: pending.requestId,
        expected_content_version: pending.expectedVersion,
        preview_token: pending.token,
      },
    )
    await applySplitAdoptionResult(result, pending)
  } catch (err) {
    if (isIndeterminate(err)) {
      splitAdoptError.value =
        '拆分采用结果未确认：已保留原请求，不会自动重试；请查询原回执'
      return 'indeterminate'
    }
    splitAdoptPending.value = null
    if (err instanceof ApiError && (err.code === 'VERSION_CONFLICT' || err.status === 409)) {
      await enterConflict(pending.planId, pending.expectedVersion)
      return 'conflict'
    }
    if (err instanceof ApiError && err.code === 'AI_SOURCE_CHANGED') {
      return reviewedSplitAdoptionFallback(flow,
        '原文或生成输入已变化：本次未建立拆分基准，已按普通保存保留教师文字；如仍需基准请重新拆分。',
        true)
    }
    if (err instanceof ApiError && err.code === 'AI_TARGET_CHANGED') {
      return reviewedSplitAdoptionFallback(flow,
        '拆分候选的待替换字段已变化：本次按普通保存处理，未建立拆分基准。',
        true)
    }
    if (err instanceof ApiError && err.code === 'AI_PREVIEW_EXPIRED') {
      return reviewedSplitAdoptionFallback(flow,
        '拆分采用比较已失效：本次按普通保存处理，可再次保存重试。')
    }
    if (err instanceof ApiError && err.code === 'AI_CONTRACT_OBSOLETE') {
      return reviewedSplitAdoptionFallback(flow,
        '拆分候选使用的指导契约已过期：本次按普通保存处理，未建立拆分基准。',
        true)
    }
    return reviewedSplitAdoptionFallback(flow,
      err instanceof ApiError
        ? `拆分采用未完成：${err.message}；本次按普通保存处理。`
        : '拆分采用未完成：本次按普通保存处理。')
  }
  if (phase.value === 'conflict') return 'conflict'
  if (splitAdoptPending.value) {
    // The adopt was submitted but the new version could not be read.
    return 'indeterminate'
  }
  if (splitAdoptError.value) return 'fallback'
  return 'adopted'
}

async function handleReviewedSplitPreviewError(
  flow: NonNullable<typeof splitFlow.value>,
  err: unknown,
  planId: string,
  expectedVersion: number,
): Promise<'fallback' | 'conflict'> {
  if (err instanceof ApiError && (err.code === 'VERSION_CONFLICT' || err.status === 409)) {
    await enterConflict(planId, expectedVersion)
    return 'conflict'
  }
  if (err instanceof ApiError && err.code === 'AI_SOURCE_CHANGED') {
    return reviewedSplitAdoptionFallback(flow,
      '原文或生成输入已变化：本次未建立拆分基准，已按普通保存保留教师文字；如仍需基准请重新拆分。',
      true)
  }
  if (err instanceof ApiError && err.code === 'AI_TARGET_CHANGED') {
    return reviewedSplitAdoptionFallback(flow,
      '拆分候选的待替换字段已变化：本次按普通保存处理，未建立拆分基准。',
      true)
  }
  if (err instanceof ApiError && err.code === 'AI_CONTRACT_OBSOLETE') {
    return reviewedSplitAdoptionFallback(flow,
      '拆分候选使用的指导契约已过期：本次按普通保存处理，未建立拆分基准。',
      true)
  }
  return reviewedSplitAdoptionFallback(flow,
    err instanceof ApiError
      ? `拆分采用比较失败：${err.message}；本次按普通保存处理。`
      : '拆分采用比较失败：本次按普通保存处理。')
}

async function applySplitAdoptionResult(
  result: AdoptionResult,
  pending: SplitAdoptPending,
): Promise<void> {
  if (
    result.request_id !== pending.requestId
    || result.plan_id !== pending.planId
    || result.candidate_id !== pending.candidateId
  ) {
    splitAdoptError.value = '采用回执与当前拆分适龄请求不一致：请查询原提交结果'
    return
  }
  const targetPlan = plan.value
  if (!targetPlan || targetPlan.id !== pending.planId) {
    splitAdoptError.value = '采用已保存，但当前已切换计划；请回到原计划核对'
    return
  }
  try {
    const server = await apiGet<DailyPlan>(
      `/api/daily-plans/${pathSegment(pending.planId)}`,
    )
    if (!editorAlive || !plan.value || plan.value.id !== pending.planId) return
    if (
      server.current_content_version !== result.content_version
      || editEpoch.value !== pending.epochAtAdopt
    ) {
      conflict.value = {
        attemptedVersion: pending.expectedVersion,
        server,
      }
      const adoptionLabel = pending.reviewKind === 'draft' ? '拆分采用' : '适龄采用'
      conflictNotice.value = editEpoch.value !== pending.epochAtAdopt
        ? `${adoptionLabel}已保存到服务端，但提交后编辑区又有新输入：未自动改写，请比较后处理。`
        : `${adoptionLabel}已保存到服务端，但当前编辑区已有更新：未自动改写，请比较后处理。`
      phase.value = 'conflict'
      splitAdoptPending.value = null
      return
    }
    const live = form.value
    const serverGroup = serverToForm(server.content.adopted_content).group_activity
    applyServerBaselineKeepingInput(server)
    form.value = { ...live, group_activity: serverGroup }
    touchEpoch()
    const flow = splitFlow.value
    if (flow && flow.splitCandidateId === pending.candidateId) {
      flow.applied = true
      flow.cancelled = false
      flow.appliedVersion = result.content_version
      flow.sourceGroup = { ...serverGroup }
      flow.process = serverGroup.process
      // A saved reviewed draft uses the teacher's six fields, not a pending
      // adapt result; its change metadata must not color a later process edit.
      if (pending.reviewKind === 'draft') flow.processChange = null
      const splitBaseline = flow.originalProcess ?? ''
      flow.savedWithoutAdaptation = flow.adaptNewRule === true
        && splitBaseline.trim() !== ''
        && sameAdaptProcess(serverGroup.process, splitBaseline)
      flow.message = flow.savedWithoutAdaptation
        ? `已保存（内容版本 v${result.content_version}）；当前过程仍与拆分基准相同，尚未完成教学调整。`
        : result.changed === false
          ? `该${pending.reviewKind === 'draft' ? '拆分' : '适龄'}结果此前已保存（内容版本 v${result.content_version}），无需重复写入。`
          : pending.reviewKind === 'draft'
            ? `已采用拆分并保存（内容版本 v${result.content_version}）；已建立拆分来源与初始基准。`
            : flow.processChange?.operation === 'no_change'
              && flow.adaptNewRule !== true
              ? `已采用并保存（内容版本 v${result.content_version}）；适龄结果无需调整。`
              : `已采用并保存适龄结果（内容版本 v${result.content_version}）`
    }
    const splitExplicit = splitExplicitDisplay.value
    explicitProcessDisplay.value = splitExplicit
      && splitExplicit.planId === pending.planId
      && splitExplicit.splitCandidateId === pending.candidateId
      && serverGroup.process.trim() !== ''
      ? {
          planId: pending.planId,
          process: serverGroup.process,
          baseline: splitExplicit.baseline,
          target: splitExplicit.target,
        }
      : null
    splitExplicitDisplay.value = null
    focusLayoutSection('group')
    splitAdoptPending.value = null
    splitAdoptError.value = ''
    if (splitFlow.value?.savedWithoutAdaptation) {
      ElMessage.warning(
        '已保存草稿：当前过程仍与拆分基准相同，尚未完成本园要求的教学调整。可重新调整或手工修改后再次保存。',
      )
    } else if (result.changed === false) {
      ElMessage.success(
        `该${pending.reviewKind === 'draft' ? '拆分' : '适龄'}结果此前已保存（内容版本 v${result.content_version}），本次未重复写入`,
      )
    } else {
      ElMessage.success(pending.reviewKind === 'draft'
        ? `已采用拆分并保存（内容版本 v${result.content_version}）`
        : `已采用并保存适龄结果（内容版本 v${result.content_version}）`)
    }
    scheduleAutoShare(server)
  } catch (err) {
    splitAdoptError.value = err instanceof ApiError
      ? `采用已保存，但读取新版本失败：${err.message}`
      : '采用已保存，但读取新版本失败；当前输入已保留'
  }
}

async function querySplitAdoptPending(): Promise<void> {
  const pending = splitAdoptPending.value
  if (!pending || splitAdoptBusy.value) return
  splitAdoptBusy.value = true
  splitAdoptError.value = ''
  try {
    const query = await queryAiReceipt(pending.requestId)
    if (splitAdoptPending.value?.requestId !== pending.requestId) return
    if (query.state === 'found' && query.result) {
      await applySplitAdoptionResult(
        query.result as unknown as AdoptionResult,
        pending,
      )
      return
    }
    splitAdoptError.value = receiptMessage(query)
  } finally {
    splitAdoptBusy.value = false
  }
}

async function adoptSplitAdaptInline(): Promise<void> {
  if (splitAdoptInFlight) {
    await splitAdoptInFlight
    return
  }
  const run = performSplitAdaptAdoption()
  splitAdoptInFlight = run
  try {
    await run
  } finally {
    if (splitAdoptInFlight === run) splitAdoptInFlight = null
  }
}

async function performSplitAdaptAdoption(): Promise<void> {
  // If a normal save was clicked first, let it finish so adoption binds to the
  // new version instead of conflicting with an already accepted draft.
  if (inFlight) await inFlight
  const flow = splitFlow.value
  if (
    !flow
    || flow.status !== 'ready'
    || !flow.process
    || flow.cancelled
    || flow.applied
    || flow.adoptionBlocked
    || splitReviewStale.value
    || splitAdoptPending.value
    || splitAdoptBusy.value
  ) return
  if (editDisabled.value || !plan.value) return
  if (flow.adaptNewRule && adaptRequirementUnmet(
    flow.process,
    flow.originalProcess ?? '',
  )) {
    flow.requirementUnmet = true
    splitAdoptError.value =
      '本次适龄结果未达标：必须新增或实际修改一个教学一级环节。请重新调整或手工修改后再采用。'
    return
  }
  const sourceAdaptCandidateId = flow.adaptNewRule
    ? flow.adaptCandidateId
    : undefined
  if (flow.adaptNewRule && !sourceAdaptCandidateId) {
    splitAdoptError.value = '未找到本次适龄候选：请重新生成适龄结果后再合并采用'
    return
  }
  const edited = splitEditedCandidate(flow)
  if (!edited) return
  const planId = flow.planId
  const candidateId = flow.splitCandidateId
  // Bind to the live business version; the source snapshot guard above has
  // already proved it is either unchanged or the same auto-filled group.
  const expectedVersion = plan.value.current_content_version
  splitAdoptBusy.value = true
  splitAdoptError.value = ''
  try {
    const preview = await apiPost<AdoptionPreview>(
      `/api/daily-plans/${pathSegment(planId)}/ai-candidates/${pathSegment(candidateId)}/preview-adoption`,
      {
        expected_content_version: expectedVersion,
        selected_targets: ['group_activity'],
        edited_candidate: edited,
        ...(sourceAdaptCandidateId
          ? { source_adapt_candidate_id: sourceAdaptCandidateId }
          : {}),
      },
    )
    if (
      !editorAlive
      || !plan.value
      || plan.value.id !== planId
      || plan.value.current_content_version !== expectedVersion
      || splitReviewStale.value
    ) {
      splitAdoptError.value = '采用前页面或过程已变化：未提交采用，当前输入已保留'
      return
    }
    const pending: SplitAdoptPending = {
      requestId: crypto.randomUUID(),
      planId,
      candidateId,
      expectedVersion,
      token: preview.preview_token,
      edited,
      epochAtAdopt: captureEpoch(),
      reviewKind: 'adapt',
    }
    splitAdoptPending.value = pending
    const result = await apiPost<AdoptionResult>(
      `/api/daily-plans/${pathSegment(planId)}/ai-candidates/${pathSegment(candidateId)}/adopt`,
      {
        request_id: pending.requestId,
        expected_content_version: expectedVersion,
        preview_token: pending.token,
      },
    )
    await applySplitAdoptionResult(result, pending)
  } catch (err) {
    if (isIndeterminate(err)) {
      splitAdoptError.value =
        '适龄采用结果未确认：已保留原请求，不会自动重试；请查询原回执'
      return
    }
    splitAdoptPending.value = null
    if (err instanceof ApiError) {
      if (err.code === 'AI_SOURCE_CHANGED') {
        splitAdoptError.value = '生成输入已变化：该拆分候选不能采用，请重新拆分'
      } else if (err.code === 'AI_TARGET_CHANGED') {
        splitAdoptError.value = '待替换字段已变化：未提交采用，请核对后重新拆分'
      } else if (err.code === 'AI_PREVIEW_EXPIRED') {
        splitAdoptError.value = '采用比较已失效：未提交采用，请重新确认'
      } else if (err.code === 'VERSION_CONFLICT') {
        splitAdoptError.value = '计划版本已变化：未提交采用，请重新打开当前版本'
      } else {
        splitAdoptError.value = err.message
      }
    } else {
      splitAdoptError.value = `适龄采用失败：${String(err)}`
    }
  } finally {
    splitAdoptBusy.value = false
  }
}

function modifySplitAdaptInline(): void {
  if (editDisabled.value) return
  modifySection.value = 'group'
  modifyInstruction.value = ''
  modifyOpen.value = true
}

function cancelSplitAdaptInline(): void {
  const flow = splitFlow.value
  if (!flow || flow.applied || splitCancelStale.value) return
  if (flow.originalProcess !== undefined) {
    form.value = {
      ...form.value,
      group_activity: {
        ...form.value.group_activity,
        process: flow.originalProcess,
      },
    }
    touchEpoch()
  }
  flow.cancelled = true
  flow.applied = false
  flow.process = undefined
  flow.processChange = null
  splitExplicitDisplay.value = null
  focusLayoutSection('group')
  ElMessage.info('已取消适龄修改，保留拆分原过程')
}

/**
 * Apply an adopt result only when the editor is still on the adopted plan and
 * the edit epoch still matches; any external-plan or late response never
 * touches the current plan/form/baseline (R11).
 */
async function onCandidateAdopted(
  result: AdoptionResult,
  epochAtAdopt: number,
  origin?: CandidateAdoptionOrigin,
  explicit?: { baseline: string; target: ProcessTarget } | null,
  change?: { meta: ProcessChangeMeta; baseline: string } | null,
): Promise<void> {
  candidateOpen.value = false
  candidateDraftActive.value = false
  const targetPlan = result.plan_id
  if (!plan.value || plan.value.id !== targetPlan) return
  try {
    const server = await apiGet<DailyPlan>(`/api/daily-plans/${pathSegment(targetPlan)}`)
    if (!editorAlive) return
    if (!plan.value || plan.value.id !== targetPlan || server.id !== targetPlan) return
    if (editEpoch.value === epochAtAdopt) {
      applyPlan(server)
      const adoptedProcess = server.content.adopted_content.group_activity?.process ?? ''
      explicitProcessDisplay.value = explicit && adoptedProcess.trim() !== ''
        ? {
            planId: targetPlan,
            process: adoptedProcess,
            baseline: explicit.baseline,
            target: explicit.target,
          }
        : change && adoptedProcess.trim() !== ''
          ? {
              planId: targetPlan,
              process: adoptedProcess,
              baseline: change.baseline,
              target: processTargetFromChange(change.meta),
              change: change.meta,
            }
          : null
      if (origin?.taskType === 'daily_lesson_split') {
        splitFlow.value = null
        // Adoption has already written and reloaded the plan; move the
        // continuous document to the collective-activity section.
        await nextTick()
        focusLayoutSection('group')
      }
      ElMessage.success(result.changed === false
        ? `该结果此前已保存（内容版本 v${result.content_version}），本次未重复写入`
        : `已采用并保存（内容版本 v${result.content_version}）`)
      scheduleAutoShare(server)
    } else {
      // R11: the body changed after the adopt was submitted. Never advance the
      // baseline/version or silently rebase; keep the original input and
      // surface the saved version through the existing conflict protection so
      // the teacher compares before deciding (a normal save would otherwise
      // write the adopted process back to an old value with a stale version).
      conflict.value = {
        attemptedVersion: plan.value.current_content_version,
        server,
      }
      indeterminate.value = null
      phase.value = 'conflict'
      ElMessage.warning(
        '采用已保存到服务端，但当前编辑区已有更新：请比较后处理，未自动改写正文',
      )
    }
  } catch (err) {
    if (!editorAlive) return
    errorText.value =
      err instanceof ApiError ? err.message : `读取已采用版本失败：${String(err)}`
  }
}

// -- leave actions -------------------------------------------------------------

function leave(kind: 'calendar' | 'date' | 'settings', run: () => Promise<'left' | 'stayed'> | 'left' | 'stayed'): void {
  emit('leave', kind, run)
}

function backToCalendar(): void {
  leave('calendar', () => 'left')
}

function goSettings(): void {
  leave('settings', () => 'left')
}

// -- consolidated generation entries ------------------------------------------

const AI_ACTION_SECTIONS: Partial<Record<TaskType, DailyLayoutSectionKey>> = {
  daily_lesson_split: 'raw',
  daily_process_adapt: 'group',
  daily_other_activities: 'morning',
  daily_reflection_generate: 'reflection',
}

/**
 * Generation entries live behind the consolidated dialogs. Make the matching
 * reading column current before starting so guidance, prerequisites, live
 * reasoning/progress and error/unknown receipts stay reachable.
 */
function onAiActionStart(taskType: TaskType): void {
  if (layoutEditing.value) return
  if (taskType === 'daily_lesson_split' && plan.value) {
    splitStartGuard.value = {
      planId: plan.value.id,
      version: plan.value.current_content_version,
      epoch: editEpoch.value,
      content: contentProjection(form.value),
    }
  }
  // Generation progress is a page-level inline card; it must never pop a modal
  // over the teacher's current column.
  const section = AI_ACTION_SECTIONS[taskType]
  if (section) focusLayoutSection(section)
}

/**
 * 「生成其他活动内容」：一次点击直接发起一个完整的其他活动生成请求，
 * 一次提供晨间活动、晨间谈话、活动后游戏、下午户外全部四个板块
 * （不带 target_section）。逐栏选择生成保留在「修改指定内容」里。
 */
function startGenerateActivities(): void {
  if (layoutEditing.value) {
    ElMessage.info('栏目编辑弹窗未关闭：请先确定或取消后再发起 AI 生成')
    return
  }
  if (!plan.value) {
    ElMessage.warning('草稿尚未保存：请先保存并创建日计划后再生成其他活动内容')
    return
  }
  onAiActionStart('daily_other_activities')
  void aiTaskPanelRef.value?.trigger?.('daily_other_activities')
}

/**
 * 「填写今日活动状况（生成一日活动反思）」opens the material editor on the
 * current page. The editor itself carries the explicit 生成一日活动反思 button;
 * submitting there keeps every activity/materials gate and reports progress in
 * the page-level inline card, never in a modal.
 */
function startGenerateReflection(): void {
  if (layoutEditing.value) {
    ElMessage.info('栏目编辑弹窗未关闭：请先确定或取消后再发起反思')
    return
  }
  if (!plan.value) {
    ElMessage.warning('草稿尚未保存：请先保存并创建日计划后再填写活动状况')
    return
  }
  focusLayoutSection('reflection')
  reflectionLayoutInstruction.value = ''
  openLayoutEditor('reflection')
}

function canGenerateReflectionFromLayout(): boolean {
  return (
    layoutEditing.value === 'reflection'
    && !!plan.value
    && !layoutConfirmDisabled.value
    && reflectionGateReady.value
    && layoutDraft.value.materials.trim() !== ''
  )
}

function layoutReflectionGenerateTitle(): string {
  if (!plan.value) return '草稿尚未保存：请先保存并创建日计划后再生成反思'
  if (!reflectionGateReady.value) {
    return `当天活动尚未填写完整：缺少${reflectionMissingBoard.value}；补齐后只写一句即可`
  }
  if (layoutDraft.value.materials.trim() === '') {
    return '请先写一句今日活动情况或调整设想（不需要抄写完整活动过程）'
  }
  return '保存当前草稿后，直接生成并保存到今日一日反思；进度显示在页面右下角'
}

async function generateReflectionFromLayout(): Promise<void> {
  if (layoutEditing.value !== 'reflection') return
  if (!plan.value) {
    ElMessage.warning('草稿尚未保存：请先保存并创建日计划后再生成反思')
    return
  }
  if (!reflectionGateReady.value) {
    ElMessage.warning(`当天活动尚未填写完整：缺少${reflectionMissingBoard.value}`)
    return
  }
  if (layoutDraft.value.materials.trim() === '') {
    ElMessage.warning(
      '请先写一句今日活动情况或调整设想：没有教师输入时不生成，避免把未观察的内容当作事实',
    )
    return
  }
  // Fill the modal copy back into the live draft first, so the task uses the
  // sentence the teacher just typed (and the current reflection text).
  await confirmLayoutEdit()
  if (layoutEditing.value) return
  await createReflectionTask(reflectionLayoutInstruction.value)
}

// -- 修改指定内容: one dialog for the column and its requirement ---------------

type ModifyAiMeta =
  | { kind: 'section'; key: OtherSection; label: string }
  | { kind: 'adapt'; label: string }
  | { kind: 'reflection'; label: string }

/** The existing AI workflow each column already owns, nothing new invented. */
const MODIFY_AI: Partial<Record<DailyLayoutSectionKey, ModifyAiMeta>> = {
  morning: { kind: 'section', key: 'morning_games', label: '晨间活动' },
  talk: { kind: 'section', key: 'morning_talk', label: '晨间谈话' },
  group: { kind: 'adapt', label: '集体活动过程适龄调整' },
  post: { kind: 'section', key: 'post_group_games', label: '活动后游戏' },
  afternoon: { kind: 'section', key: 'afternoon_outdoor', label: '下午户外' },
  reflection: { kind: 'reflection', label: '一日反思' },
}

const modifyAiMeta = computed(() => MODIFY_AI[modifySection.value] ?? null)

type ModifyProcessMode = 'free' | 'modify' | 'insert'
const modifyProcessMode = ref<ModifyProcessMode>('free')
const modifyProcessIndex = ref<number | null>(null)
const modifyProcessAnchor = ref('')

/**
 * The split review that can still start a linked adapt task from its original
 * split candidate. When it owns the dialog, the selectable units must come from
 * that same original process, not from an adapted preview that the backend will
 * not use as the patch source.
 */
const splitProcessReviseFlow = computed(() => {
  const flow = splitFlow.value
  if (
    !flow
    || !plan.value
    || !flow.autoFilled
    || flow.cancelled
    || flow.applied
    || flow.planId !== plan.value.id
    || plan.value.current_content_version !== flow.contentVersion
    || (
      flow.sourceRawLesson !== undefined
      && (plan.value.content.raw_lesson_plan ?? '') !== flow.sourceRawLesson
    )
  ) return null
  return flow
})

/** The exact process the next explicit request will be based on. */
const modifyProcessBaseline = computed(() => {
  if (modifySection.value !== 'group') return ''
  const flow = splitProcessReviseFlow.value
  if (flow) {
    return flow.originalProcess && flow.originalProcess.trim() !== ''
      ? flow.originalProcess
      : form.value.group_activity.process
  }
  return form.value.group_activity.process
})
const modifyProcessBaselineLabel = computed(() =>
  splitProcessReviseFlow.value
    ? '拆分原过程（尚未采用的适龄流程按此基准定位）'
    : '当前过程（保存后按此基准定位）',
)
const modifyProcessUnits = computed(() => splitProcessUnits(modifyProcessBaseline.value))
const modifyProcessTarget = computed<ProcessTarget | null>(() => {
  if (modifySection.value !== 'group' || modifyProcessMode.value === 'free') return null
  const index = modifyProcessIndex.value
  if (index === null) return null
  if (modifyProcessMode.value === 'insert' && index === 0) {
    return { mode: 'insert', index: 0 }
  }
  if (!modifyProcessUnits.value.some((unit) => unit.index === index)) return null
  return { mode: modifyProcessMode.value, index }
})

function resetModifyProcessTarget(): void {
  modifyProcessMode.value = 'free'
  modifyProcessIndex.value = null
  modifyProcessAnchor.value = ''
}

function modifyInsertLabel(index: number): string {
  if (index === 0) return '放在最前'
  const unit = modifyProcessUnits.value.find((item) => item.index === index)
  return unit
    ? `放在第 ${index} 环节之后${unit.title ? `（${unit.title}）` : ''}`
    : `放在第 ${index} 环节之后`
}

watch(modifySection, (section) => {
  if (section !== 'group') resetModifyProcessTarget()
})

watch(modifyProcessMode, (mode) => {
  if (mode === 'free') {
    modifyProcessIndex.value = null
    modifyProcessAnchor.value = ''
    return
  }
  modifyProcessIndex.value = mode === 'insert' ? 0 : null
  modifyProcessAnchor.value = ''
})

watch(modifyProcessIndex, (index) => {
  const unit = modifyProcessUnits.value.find((item) => item.index === index)
  modifyProcessAnchor.value = unit?.body ?? ''
})

/** Keep a selected unit attached to the same baseline text when it moves. */
watch(modifyProcessUnits, (units) => {
  if (modifyProcessMode.value === 'free') return
  if (modifyProcessMode.value === 'insert' && modifyProcessIndex.value === 0) return
  const matched = matchProcessUnitIndex(units, modifyProcessAnchor.value)
  if (matched === null) {
    resetModifyProcessTarget()
    return
  }
  if (modifyProcessIndex.value !== matched) modifyProcessIndex.value = matched
})

function morningGroupsText(): string {
  return form.value.morning_games
    .map((group) => {
      const lines = [
        `${group.group_kind === 'collective' ? '集体游戏组' : '自主游戏组（自选）'}：${
          group.games.map((game) => game.name).join('、') || '（未填写游戏名称）'
        }`,
      ]
      if (group.focus_guidance.trim()) lines.push(`重点指导（游戏名称）：${group.focus_guidance}`)
      if (group.shared_objectives.trim()) {
        lines.push(
          `${group.group_kind === 'collective' ? '集体目标' : '自选游戏目标（仅周计划使用）'}：${group.shared_objectives}`,
        )
      }
      if (group.guidance_points.trim()) lines.push(`指导要点：${group.guidance_points}`)
      return lines.join('\n')
    })
    .join('\n')
}

function postGroupsText(): string {
  return form.value.post_group_games
    .map((group) => {
      const lines = [
        `${postContextLabel(group.context_kind)}${group.area ? `：${group.area}` : ''}`,
      ]
      if (group.games.length) lines.push(`游戏名称：${group.games.map((game) => game.name).join('、')}`)
      if (group.focus_guidance.trim()) lines.push(`重点指导（区域名称）：${group.focus_guidance}`)
      if (group.objectives.trim()) lines.push(`目标：${group.objectives}`)
      if (group.guidance.trim()) lines.push(`指导：${group.guidance}`)
      if (group.support_strategy.trim()) lines.push(`支持策略：${group.support_strategy}`)
      return lines.join('\n')
    })
    .join('\n')
}

/** Read-only summary of the currently chosen column, full fields included. */
const modifySectionText = computed(() => {
  switch (modifySection.value) {
    case 'raw':
      return rawLessonPlan.value
    case 'morning':
      return morningGroupsText()
    case 'talk':
      return [form.value.morning_talk.topic, form.value.morning_talk.questions]
        .filter((value) => value.trim() !== '')
        .map((value, index) => (index === 0 ? `话题：${value}` : `问题设计：${value}`))
        .join('\n')
    case 'group': {
      const activity = form.value.group_activity
      const entries: Array<[string, string]> = [
        ['活动主题', activity.theme],
        ['目标', activity.objectives],
        ['准备', activity.preparation],
        ['重点', activity.key_points],
        ['难点', activity.difficult_points],
        ['过程', modifyProcessBaseline.value || activity.process],
      ]
      return entries
        .filter(([, value]) => value.trim() !== '')
        .map(([label, value]) => `${label}：${value}`)
        .join('\n')
    }
    case 'post':
      return postGroupsText()
    case 'afternoon': {
      const afternoon = form.value.afternoon_outdoor
      const lines: string[] = []
      if (afternoon.area.trim()) lines.push(`区域名称：${afternoon.area}`)
      if (afternoon.games.length) {
        lines.push(`游戏名称：${afternoon.games.map((game) => game.name).join('、')}`)
      }
      if (afternoon.observation_focus.trim()) lines.push(`重点观察（区域名称）：${afternoon.observation_focus}`)
      if (afternoon.objectives.trim()) lines.push(`目标：${afternoon.objectives}`)
      if (afternoon.guidance.trim()) lines.push(`指导：${afternoon.guidance}`)
      if (afternoon.support_strategy.trim()) lines.push(`支持策略：${afternoon.support_strategy}`)
      return lines.join('\n')
    }
    case 'reflection':
      return form.value.reflection
  }
})

function openModifySection(): void {
  if (props.frozen) return
  // Keep both the last requirement and an explicit process target so a
  // failed/unknown generation can be retried without changing its meaning; the
  // target watcher still rebinds or clears it when the baseline text changes.
  modifyOpen.value = true
}

/** Hand edit goes straight to the existing per-column independent-copy dialog. */
function submitModifyEdit(): void {
  const section = modifySection.value
  modifyOpen.value = false
  openLayoutEditor(section)
}

/**
 * One confirmation step submits the selected column's existing AI operation
 * with the requirement typed in this dialog. No second "AI 生成 / 定向修改"
 * chooser is opened; progress stays in the page-level inline card.
 */
async function submitModifyRequest(): Promise<void> {
  const meta = modifyAiMeta.value
  if (!meta || !plan.value || props.frozen) return
  const requirement = modifyInstruction.value.trim()
  let instruction = requirement
  if (meta.kind === 'adapt' && modifyProcessMode.value !== 'free') {
    const target = modifyProcessTarget.value
    if (!target) {
      ElMessage.warning('请选择要修改或新增的过程环节')
      return
    }
    instruction = buildProcessRevisionInstruction(target, requirement)
  }
  if (meta.kind === 'reflection' && reflectionMaterials.value.trim() === '') {
    modifyOpen.value = false
    focusLayoutSection('reflection')
    reflectionLayoutInstruction.value = instruction
    openLayoutEditor('reflection')
    ElMessage.warning('请先写一句今日活动情况或调整设想；没有教师输入时不生成，避免把未观察的内容当作事实')
    return
  }
  if (meta.kind === 'adapt') {
    const flow = splitFlow.value
    if (
      flow
      && flow.autoFilled
      && !flow.cancelled
      && !flow.applied
      && flow.planId === plan.value.id
      && plan.value.current_content_version === flow.contentVersion
      && (
        flow.sourceRawLesson === undefined
        || (plan.value.content.raw_lesson_plan ?? '') === flow.sourceRawLesson
      )
    ) {
      if (flow.status === 'pending' || flow.status === 'unknown') {
        ElMessage.warning('适龄修改正在生成：请等待当前任务结果或先查询原任务')
        return
      }
      if (flow.status !== 'ready') {
        ElMessage.warning('当前拆分适龄结果未就绪：请先重试或重新拆分')
        return
      }
      if (!instruction) {
        ElMessage.warning('请填写具体修改要求')
        return
      }
      modifyOpen.value = false
      focusLayoutSection('group')
      void reviseSplitAdaptInline(instruction)
      return
    }
  }
  modifyOpen.value = false
  if (meta.kind === 'section') {
    const section = SECTION_AI.find((item) => item.key === meta.key)
    if (section) focusLayoutSection(section.layout)
    void aiTaskPanelRef.value?.triggerOtherSection?.(meta.key, instruction)
    return
  }
  if (meta.kind === 'reflection') {
    focusLayoutSection('reflection')
    void createReflectionTask(instruction)
    return
  }
  focusLayoutSection('group')
  const task = await aiTaskPanelRef.value?.trigger?.('daily_process_adapt', { instruction })
  if (!task || !editorAlive || !plan.value) return
  if (
    task.plan_id !== plan.value.id
    || task.task_type !== 'daily_process_adapt'
  ) return
  genericAdaptAuto.value = {
    taskId: task.id,
    planId: plan.value.id,
    version: plan.value.current_content_version,
    epoch: editEpoch.value,
    content: contentProjection(form.value),
    instruction,
  }
  if (task.status === 'succeeded') void onAdaptUpdated(task)
}

// -- 任务: the auxiliary entry for AI tasks + version history -----------------

function openTasksAi(): void {
  tasksOpen.value = false
  aiTaskDialogOpen.value = true
}

/** History keeps its own guarded open flow (save first, never over a dirty body). */
function openTasksHistory(): void {
  tasksOpen.value = false
  void openHistory()
}

let splitFromRailBusy = false

/**
 * 拆分教案并修改 is the first main operation and the head of the real
 * workflow: an empty raw lesson opens the original-lesson input dialog first
 * (paste + confirm fills the draft only); with raw text present the body is
 * saved through the normal guarded path, the explicit split task starts, and
 * the split + age-appropriate review happens in the candidate dialog. A
 * failed or unknown save never registers a task, and the panel's own guard
 * still blocks duplicate/pending/live requests.
 */
async function startSplitFromRail(): Promise<void> {
  if (props.frozen) return
  if (layoutEditing.value) {
    ElMessage.info('栏目编辑弹窗未关闭：请先确定或取消后再发起教案拆分')
    return
  }
  if (splitFromRailBusy) return
  if (!hasRaw.value) {
    ElMessage.warning(
      '原始教案为空：请在弹窗中粘贴原文并“确定填回草稿”；填好后主操作会变为“拆分教案并修改”',
    )
    openLayoutEditor('raw')
    return
  }
  splitFromRailBusy = true
  try {
    onAiActionStart('daily_lesson_split')
    const outcome = await saveCurrent()
    if (outcome !== 'saved' && outcome !== 'unchanged') {
      if (outcome === 'conflict') {
        ElMessage.warning('内容版本冲突：本地编辑已保留，未发起教案拆分')
      } else if (outcome === 'indeterminate') {
        ElMessage.warning('保存结果待核对：未发起教案拆分，请先核对服务端内容')
      } else {
        ElMessage.error(errorText.value || '保存失败：未发起教案拆分')
      }
      return
    }
    await nextTick()
    if (!editorAlive || props.frozen || !plan.value) return
    splitStartGuard.value = {
      planId: plan.value.id,
      version: plan.value.current_content_version,
      epoch: editEpoch.value,
      content: contentProjection(form.value),
    }
    // A new plan mounts the single task panel only after the create response
    // is applied; wait for its ref before triggering the same explicit action.
    let panel = aiTaskPanelRef.value
    for (let attempt = 0; attempt < 5 && !panel?.trigger; attempt += 1) {
      await nextTick()
      panel = aiTaskPanelRef.value
    }
    if (!panel?.trigger) {
      ElMessage.warning('AI 任务面板尚未就绪：请从“任务”入口打开 AI 任务与历史后重试')
      return
    }
    await panel.trigger('daily_lesson_split')
  } finally {
    splitFromRailBusy = false
  }
}

function shiftIsoDate(value: string, days: number): string {
  const [year, month, day] = value.split('-').map(Number)
  const date = new Date(Date.UTC(2000, (month || 1) - 1, day || 1))
  date.setUTCFullYear(year || 2000)
  date.setUTCDate(date.getUTCDate() + days)
  return `${String(date.getUTCFullYear()).padStart(4, '0')}-${String(date.getUTCMonth() + 1).padStart(2, '0')}-${String(date.getUTCDate()).padStart(2, '0')}`
}

function shiftDay(days: number): void {
  const value = shiftIsoDate(props.planDate, days)
  onDateChange(value)
}

function onDateChange(value: string | null): void {
  if (!value || value === props.planDate) return
  leave('date', () => {
    // The new date is resolved by the editor's create mode: an existing
    // record opens by date, otherwise the same editable unsaved draft opens.
    emit('open-editor', value, 'create')
    return 'left'
  })
}

// -- lifecycle -----------------------------------------------------------------

const bridge: EditorBridge = {
  // Unresolved create/unknown/conflict states remain a leave barrier even if
  // the live form was edited back to its initial value.
  isDirty: () =>
    dirty.value ||
    draftCreateUnknown.value !== null ||
    indeterminate.value !== null ||
    conflict.value !== null ||
    splitAdoptPending.value !== null,
  identity: () => (editorKey.value ? `${editorKey.value}:${editEpoch.value}` : 'none'),
  settle: () => settleComposition(),
  saveCurrent: async () => {
    if (layoutEditing.value) {
      ElMessage.warning('请先确定或取消当前栏目的编辑，再保存日计划')
      return 'failed'
    }
    return saveCurrent()
  },
  blockingDraft: () =>
    candidateDraftActive.value
      ? {
          kind: 'candidate',
          message:
            '候选预览有未采用的编辑：请采用并保存，或取消本次候选编辑后再离开',
        }
      : modifyOpen.value && modifyInstruction.value.trim() !== ''
        ? {
            kind: 'candidate',
            message: '修改指定内容有未提交的要求：请提交修改或取消后再离开',
          }
      : layoutDraftDirty.value
        ? {
            kind: 'candidate',
            message:
              '栏目编辑弹窗有尚未确定的修改：请先点击“确定填回草稿”或取消本次编辑后再离开',
          }
      : aiTaskDraftActive.value
        ? {
            kind: 'history',
            message: 'AI 任务正在提交或结果待核对：请等待提交完成，或查询原提交结果后再离开',
          }
      : reflectionPending.value
        ? {
            kind: 'history',
            message:
              '反思任务提交结果未确认：原请求和票据仍在，请先查询回执或同键恢复后再离开',
          }
        : reflectionRequestActive.value
          ? {
              kind: 'history',
              message: '反思任务正在提交：请等待结果后再离开当前页面',
            }
          : historyRestoreBlocked.value
        ? {
            kind: 'history',
            message:
              '历史恢复正在提交或结果待核对：请先查询提交回执并完成处理后再离开',
          }
        : null,
}

watch(
  [form, rawLessonPlan, reflectionMaterials, librarySources],
  () => scheduleDailyUndoSnapshot(),
  { deep: true },
)

onMounted(() => {
  if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    window.addEventListener('kgm-request-undo', onDailyUndoShortcut)
  }
  if (typeof ResizeObserver !== 'undefined' && toolbarEl.value) {
    toolbarResizeObserver = new ResizeObserver(() => measureEditorToolbar())
    toolbarResizeObserver.observe(toolbarEl.value)
  }
  if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    window.addEventListener('resize', measureEditorToolbar)
  }
  void nextTick().then(measureEditorToolbar)
  // Verification hook for the packaged selftest driver: real page state and
  // real operations only (setText feeds the form model, save runs the real
  // manual save path).
  ;(window as unknown as { __d1Editor?: object }).__d1Editor = {
    phase: () => phase.value,
    dirty: () => dirty.value,
    draft: () => draftActive.value,
    createUnknown: () => draftCreateUnknown.value !== null,
    identity: () => bridge.identity(),
    composing: () => composing.value,
    settle: () => settleComposition(),
    version: () => plan.value?.current_content_version ?? null,
    raw: () => rawLessonPlan.value,
    content: () => JSON.parse(JSON.stringify(form.value)),
    editorKey: () => editorKey.value,
    planId: () => plan.value?.id ?? null,
    planDate: () => props.planDate,
    errorText: () => errorText.value,
    conflictActive: () => phase.value === 'conflict',
    groups: () =>
      form.value.morning_games.map((group) => ({
        group_id: group.group_id ?? null,
        game_id: group.games[0]?.game_id ?? null,
        game_name: group.games[0]?.name ?? '',
      })),
    setText: (raw: string, reflection: string) => {
      rawLessonPlan.value = raw
      form.value.reflection = reflection
      touchEpoch()
    },
    fillAll: (tag: string) => {
      form.value.morning_games = [
        markTemp({
          group_kind: 'collective',
          games: [markTemp({ name: `晨间游戏 ${tag}` })],
          focus_guidance: `重点指导 ${tag}`,
          shared_objectives: `共用目标 ${tag}`,
          guidance_points: `指导要点 ${tag}`,
        }),
      ]
      form.value.morning_talk = {
        topic: `晨间谈话 ${tag}`,
        questions: `问题设计 ${tag}`,
      }
      form.value.group_activity = {
        theme: `活动主题 ${tag}`,
        objectives: `活动目标 ${tag}`,
        preparation: `活动准备 ${tag}`,
        key_points: `活动重点 ${tag}`,
        difficult_points: `活动难点 ${tag}`,
        process: `活动过程 ${tag}`,
      }
      form.value.post_group_games = [
        markTemp({
          context_kind: 'area' as const,
          area: `区域名称 ${tag}`,
          games: [markTemp({ name: `区域游戏 ${tag}` })],
          focus_guidance: `重点指导 ${tag}`,
          objectives: `游戏目标 ${tag}`,
          guidance: `指导 ${tag}`,
          support_strategy: `支持策略 ${tag}`,
        }),
      ]
      form.value.afternoon_outdoor = {
        area: `户外区域 ${tag}`,
        games: [markTemp({ name: `下午游戏 ${tag}` })],
        observation_focus: `观察重点 ${tag}`,
        objectives: `户外目标 ${tag}`,
        guidance: `户外指导 ${tag}`,
        support_strategy: `户外支持 ${tag}`,
      }
      form.value.reflection = `反思 ${tag}`
      rawLessonPlan.value = `原始教案 ${tag}`
      touchEpoch()
    },
    save: () => manualSave(),
    clearCurrentPlan: () => clearCurrentPlan(),
    undoDailyEdit: () => undoDailyEdit(),
    confirmCreate: () => confirmCreate(),
    leaveToCalendar: () => backToCalendar(),
    goSettings: () => goSettings(),
    switchDate: (value: string | null) => onDateChange(value),
    resubmit: () => resubmitWithLatest(),
    reconcile: () => reconcileIndeterminate(),
    discardLocal: () => discardLocal(),
    candidateDraftActive: () => candidateDraftActive.value,
    candidateOpen: () => candidateOpen.value,
    candidateId: () => candidateId.value,
    reflectionMaterials: () => reflectionMaterials.value,
    setReflectionMaterials: (value: string) => {
      reflectionMaterials.value = value
    },
    reflectionTask: () => reflectionTask.value,
    reflectionPending: () => reflectionPending.value,
    reflectionRequestActive: () => reflectionRequestActive.value,
    reflectionError: () => reflectionError.value,
    reflectionGenerated: () => reflectionGenerated.value,
    createReflectionTask: () => createReflectionTask(),
    refreshReflectionTask: () => refreshReflectionTask(),
    queryReflectionCreate: () => queryReflectionCreate(),
    resubmitReflectionCreate: () => resubmitReflectionCreate(),
    openReflectionCandidate: () => openReflectionCandidate(),
    blockingDraft: () => bridge.blockingDraft?.() ?? null,
    openCandidate: (id: string) => openCandidate(id),
    onCandidateAdopted: (
      result: AdoptionResult,
      epoch: number,
      origin?: CandidateAdoptionOrigin,
      explicit?: { baseline: string; target: ProcessTarget } | null,
      change?: { meta: ProcessChangeMeta; baseline: string } | null,
    ) => onCandidateAdopted(result, epoch, origin, explicit, change),
    onCandidateDraft: (active: boolean) => onCandidateDraft(active),
    openHistory: () => openHistory(),
    historyOpen: () => historyOpen.value,
    historyBusy: () => historyRestoreBlocked.value,
    editDisabled: () => editDisabled.value,
    editEpoch: () => editEpoch.value,
    historyVersion: () => plan.value?.current_content_version ?? null,
    historyNotice: () => conflictNotice.value,
    structureCounts: () => ({
      morningGroups: form.value.morning_games.length,
      morningGames: form.value.morning_games.reduce(
        (total, group) => total + group.games.length,
        0,
      ),
      postGroups: form.value.post_group_games.length,
      postGames: form.value.post_group_games.reduce(
        (total, group) => total + group.games.length,
        0,
      ),
      afternoonGames: form.value.afternoon_outdoor.games.length,
    }),
    removeMorningGame: (groupIndex: number, gameIndex: number) =>
      removeMorningGame(groupIndex, gameIndex),
    removePostGame: (groupIndex: number, gameIndex: number) =>
      removePostGame(groupIndex, gameIndex),
    removeAfternoonGame: (gameIndex: number) => removeAfternoonGame(gameIndex),
    onHistoryRestored: (result: HistoryRestoreResult, epoch: number) =>
      onHistoryRestored(result, epoch),
    onHistoryStale: (message: string) => onHistoryStale(message),
    clearGroups: () => {
      form.value.morning_games = []
      form.value.post_group_games = []
      form.value.afternoon_outdoor.games = []
      touchEpoch()
    },
    setSplitProcess: (value: string) => {
      form.value.group_activity.process = value
      touchEpoch()
    },
    inlineEditing: () => inlineEditing.value,
    inlineSaveState: () => inlineSaveState.value,
    startInlineEdit: (section: DailyLayoutSectionKey) => startInlineEdit(section),
    finishInlineEdit: (scroll?: boolean) => finishInlineEdit(scroll),
    onInlineInput: () => onInlineInput(),
    autoSaveInlineEdits: () => autoSaveInlineEdits(),
    setInlineGroupTheme: (value: string) => {
      form.value.group_activity.theme = value
      onInlineInput()
    },
    setInlineTalkTopic: (value: string) => {
      form.value.morning_talk.topic = value
      onInlineInput()
    },
    layoutSection: () => layoutSection.value,
    selectLayoutSection: (section: DailyLayoutSectionKey) => selectLayoutSection(section),
    openLayoutEditor: (section?: DailyLayoutSectionKey) => openLayoutEditor(section),
    confirmLayoutEdit: () => confirmLayoutEdit(),
    cancelLayoutEdit: () => cancelLayoutEdit(),
    layoutEditingSection: () => layoutEditing.value,
    layoutDraftDirty: () => layoutDraftDirty.value,
    layoutComposing: () => layoutComposing.value,
    layoutConfirmDisabled: () => layoutConfirmDisabled.value,
    layoutStale: () => layoutStale.value,
    layoutDraft: () => layoutDraft.value,
    layoutOrigin: () => layoutOrigin.value,
    modifyOpen: () => modifyOpen.value,
    modifySection: () => modifySection.value,
    openModify: () => openModifySection(),
    chooseModifySection: (section: DailyLayoutSectionKey) => {
      modifySection.value = section
    },
    submitModifyEdit: () => submitModifyEdit(),
    submitModifyAi: () => submitModifyRequest(),
    tasksOpen: () => tasksOpen.value,
    openTasks: () => {
      tasksOpen.value = true
    },
    openTasksAi: () => openTasksAi(),
    openTasksHistory: () => openTasksHistory(),
    revealTarget: () => (narrowActionsViewport() ? 'actions' : 'document'),
    aiTaskDialogOpen: () => aiTaskDialogOpen.value,
    startGenerateActivities: () => startGenerateActivities(),
    startGenerateReflection: () => startGenerateReflection(),
    railSplitLabel: () => (hasRaw.value ? '拆分教案并修改' : '填入原教案'),
    splitApplied: () => splitApplied.value,
    splitFieldRows: () => splitFieldRows.value,
    splitProcessChange: () => splitProcessChange.value,
    splitProcessSegments: () => splitProcessSegments.value,
    reflectionGateReady: () => reflectionGateReady.value,
    reflectionMissingBoard: () => reflectionMissingBoard.value,
  }
  emit('register-editor', bridge)
  void load()
})

onBeforeUnmount(() => {
  editorAlive = false
  if (dailyUndoTimer !== null) {
    clearTimeout(dailyUndoTimer)
    dailyUndoTimer = null
  }
  toolbarResizeObserver?.disconnect()
  toolbarResizeObserver = null
  if (typeof window !== 'undefined' && typeof window.removeEventListener === 'function') {
    window.removeEventListener('resize', measureEditorToolbar)
  }
  if (typeof window !== 'undefined' && typeof window.removeEventListener === 'function') {
    window.removeEventListener('kgm-request-undo', onDailyUndoShortcut)
  }
  clearInlineSaveTimer()
  delete (window as unknown as { __d1Editor?: object }).__d1Editor
  emit('register-editor', null)
})
</script>

<template>
  <div
    class="editor"
    data-d1="editor"
    :style="editorToolbarStyle"
    @input="touchEpoch"
    @change="touchEpoch"
    @compositionstart="composing = true"
    @compositionend="composing = false"
  >
    <div ref="toolbarEl" class="toolbar" data-d1="editor-toolbar">
      <h2>日计划 · {{ props.planDate }}</h2>
      <div class="toolbar-meta">
        <el-button size="small" :disabled="props.frozen" data-d1="editor-prev-day" @click="shiftDay(-1)">
          上一日
        </el-button>
        <el-date-picker
          v-model="datePickerValue"
          type="date"
          value-format="YYYY-MM-DD"
          :clearable="false"
          size="small"
          :disabled="props.frozen"
          data-d1="editor-date"
          @change="onDateChange"
        />
        <el-button size="small" :disabled="props.frozen" data-d1="editor-next-day" @click="shiftDay(1)">
          下一日
        </el-button>
        <el-tag v-if="draftActive" size="small" type="warning" data-d1="draft">草稿未保存</el-tag>
        <el-tag v-else-if="dirty" size="small" type="warning" data-d1="dirty">未保存</el-tag>
        <el-tag v-if="props.frozen || locked" size="small" type="info">已锁定</el-tag>
      </div>
    </div>

    <el-dialog
      v-model="clearConfirmOpen"
      title="清空当前日计划"
      width="min(480px, 92vw)"
      :close-on-click-modal="false"
      append-to-body
      data-d1="clear-current-dialog"
    >
      <p>清空当前这份日计划的全部正文并保存为新版本？其它日期、历史版本和园本共享内容不会被删除。</p>
      <template #footer>
        <el-button data-d1="clear-current-cancel" @click="clearConfirmOpen = false">取消</el-button>
        <el-button type="danger" data-d1="clear-current-confirm" @click="clearCurrentPlan">清空并保存</el-button>
      </template>
    </el-dialog>

    <div class="editor-layout">
      <div class="editor-main">
    <el-card v-if="phase === 'loading'" class="section">
      <p class="muted">正在读取日计划…</p>
    </el-card>

    <el-card v-else-if="phase === 'failed'" class="section">
      <el-alert :title="errorText || '读取日计划失败'" type="error" :closable="false" />
      <div class="row">
        <el-button data-d1="retry-load" @click="load">重试</el-button>
        <el-button @click="backToCalendar">返回</el-button>
      </div>
    </el-card>

    <el-card v-else-if="phase === 'create_confirmation'" class="section" data-d1="create-confirmation">
      <p>日期 <strong>{{ props.planDate }}</strong> 尚无日计划。</p>
      <el-alert
        v-if="errorText"
        :title="errorText"
        type="error"
        :closable="false"
        class="section"
      />
      <div class="row">
        <el-button type="primary" data-d1="confirm-create" @click="confirmCreate">
          创建日计划
        </el-button>
        <el-button @click="backToCalendar">返回</el-button>
      </div>
      <p class="muted">创建后内容为空；所有栏目均可留空保存。</p>
    </el-card>

    <template v-else-if="plan || draftActive">
      <el-alert
        v-if="draftActive"
        type="info"
        :closable="false"
        class="section"
        data-d1="draft-notice"
        title="未保存草稿：修改请使用主操作「修改指定内容」；只有有改动时，保存、返回、切换日期或关窗才会创建当天计划；原样浏览不写库。"
      />

      <el-alert
        v-if="phase === 'conflict'"
        type="warning"
        :closable="false"
        class="section"
        data-d1="conflict"
        title="内容版本冲突（409）：本地编辑已保留，未被覆盖"
      >
        <div class="conflict-body">
          <el-alert
            v-if="conflictNotice"
            type="info"
            :closable="false"
            class="section"
            data-d1="conflict-notice"
            :title="conflictNotice"
          />
          <p>
            本次提交期望内容版本 v{{ conflict?.attemptedVersion }}，服务端已有更新。
          </p>
          <template v-if="conflict?.server">
            <p>
              服务端最新版本：<strong>v{{ conflict.server.current_content_version }}</strong>
              （更新于 {{ conflict.server.updated_at }}）
            </p>
            <p>请选择：放弃本地修改载入服务端版本，或保留本地编辑区并以其最新版本为基准重新提交（失效的组／游戏 ID 会作为新对象重新生成，文字与顺序不会丢失）。</p>
            <h4>服务端最新内容（只读，仅供比对）</h4>
            <p class="label">原始教案：</p>
            <pre class="server-block">{{ conflictServerRaw }}</pre>
            <p class="label">结构化内容：</p>
            <pre class="server-block">{{ conflictServerContent }}</pre>
            <div class="row">
              <el-button data-d1="discard-local" @click="discardLocal">
                放弃本地修改，载入服务端版本
              </el-button>
              <el-button type="primary" data-d1="resubmit-latest" @click="resubmitWithLatest">
                保留本地编辑，以服务端最新版本重新提交
              </el-button>
            </div>
          </template>
          <template v-else>
            <p>读取服务端最新版本失败。</p>
            <el-button data-d1="reload-conflict" @click="reloadConflictServer">
              重新读取服务端版本
            </el-button>
          </template>
        </div>
      </el-alert>

      <el-alert
        v-if="(indeterminate || draftCreateUnknown) && phase === 'save_failed'"
        type="warning"
        :closable="false"
        class="section"
        data-d1="indeterminate"
        title="保存结果待核对：未确认服务端是否已保存，不会自动重发"
      >
        <p v-if="errorText" class="muted">{{ errorText }}</p>
        <p v-if="draftCreateUnknown?.configConflict" class="muted">
          配置版本已变化：请点击“重新读取最新配置”，读取完成后再点击“按原提交内容重新创建”，不会自动重发。
        </p>
        <div class="row">
          <el-button
            v-if="draftCreateUnknown?.configConflict"
            data-d1="reload-config"
            :disabled="props.frozen"
            @click="requestLatestConfig"
          >
            重新读取最新配置
          </el-button>
          <el-button data-d1="reconcile" :disabled="draftRecoveryBusy" @click="reconcileIndeterminate">
            读取服务端核对
          </el-button>
          <el-button
            v-if="draftCreateUnknown"
            data-d1="resubmit-draft-create"
            :loading="draftRecoveryBusy"
            :disabled="props.frozen"
            @click="resubmitDraftCreate"
          >
            按原提交内容重新创建
          </el-button>
        </div>
      </el-alert>

      <el-alert
        v-else-if="phase === 'save_failed' && errorText"
        type="error"
        :closable="false"
        class="section"
        data-d1="save-failed"
        :title="`保存失败：${errorText}`"
      />

      <el-alert
        v-if="otherGenerated"
        :type="otherGenerated.state === 'applied' ? 'success' : 'warning'"
        :closable="false"
        class="section"
        data-d1="other-generated-notice"
        :title="otherGenerated.message"
      >
        <el-button
          v-if="otherGenerated.state === 'pending' && otherGenerated.boards.length"
          size="small"
          type="warning"
          :loading="otherFillBusy"
          data-d1="other-generated-apply"
          @click="fillPendingOtherGenerated"
        >
          填入生成结果
        </el-button>
      </el-alert>

      <el-alert
        v-if="candidateDraftActive"
        type="warning"
        :closable="false"
        class="section"
        data-d1="candidate-hidden-draft"
        title="候选编辑尚未处理：切换栏目不会丢失输入；请回到对应栏目完成采用并保存，或取消本次候选编辑。"
      />

      <!-- 2026-11-22 continuous full preview: the default view is one readable
           一日活动计划 document. Every actual column stays mounted and
           visible with all of its stored fields, groups and long text; the
           directory buttons only locate a column. Operations live in the
           rail's four main actions plus the 任务 entry, never repeated
           inside the reading document. -->
      <div
        class="daily-book"
        :class="{ 'daily-book-teleported': !!navigationTarget }"
        data-d1="daily-book"
      >
        <Teleport
          :to="navigationTarget || 'body'"
          :disabled="!navigationTarget"
        >
        <nav
          class="daily-nav"
          :class="{ 'daily-nav-in-rail': !!navigationTarget }"
          data-d1="daily-sections"
          aria-label="日计划栏目"
        >
          <span class="daily-nav-label">当天安排</span>
          <el-button
            v-for="section in LAYOUT_SECTIONS"
            :key="section.key"
            class="daily-nav-button"
            :class="{ 'daily-nav-selected': layoutSection === section.key }"
            :type="layoutSection === section.key ? 'primary' : 'default'"
            :data-d1="`layout-nav-${section.key}`"
            :aria-pressed="layoutSection === section.key ? 'true' : 'false'"
            @click="selectLayoutSection(section.key)"
          >
            {{ section.label }}
          </el-button>
        </nav>
        </Teleport>
        <div class="daily-panes">
          <header ref="docHeadEl" class="daily-doc-head" data-d1="daily-doc-head">
            <h3>一日活动计划</h3>
            <p v-if="docMetaText" class="muted">{{ docMetaText }}</p>
            <div class="read-title-actions">
              <el-button
                size="small"
                :disabled="props.frozen || editDisabled"
                data-d1="open-library-browse"
                @click="openLibraryBrowser()"
              >
                从园本活动库查找
              </el-button>
            </div>
          </header>

          <section
            class="daily-pane"
            data-d1="raw-lesson"
            :ref="(el) => setSectionEl('raw', el)"
          >
            <div class="read-title">
              <div>
                <p class="read-kicker">原始教案</p>
                <h3>原始教案（可选）</h3>
              </div>
            </div>
            <pre v-if="rawLessonPlan.trim()" class="read-pre" data-d1="read-raw-lesson">{{ rawLessonPlan }}</pre>
            <p v-else class="muted">（未填写原始教案；拆分请使用主操作“拆分教案并修改”）</p>
          </section>

          <section
            class="daily-pane"
            data-d1="layout-section-morning"
            :ref="(el) => setSectionEl('morning', el)"
          >
            <div class="read-title">
              <div>
                <p class="read-kicker">晨间活动</p>
                <h3>晨间 · {{ morningExerciseLabel }}</h3>
              </div>
              <div class="read-title-actions">
                <el-button
                  size="small"
                  text
                  type="primary"
                  :disabled="props.frozen || editDisabled"
                  data-d1="library-find-morning"
                  @click="openLibraryBrowser('morning')"
                >
                  从园本活动库查找
                </el-button>
                <el-button
                  size="small"
                  text
                  type="primary"
                  :disabled="inlineInputDisabled"
                  data-d1="inline-edit-morning"
                  @click="toggleInlineEdit('morning')"
                >
                  {{ inlineEditing === 'morning' ? '完成编辑' : '直接编辑' }}
                </el-button>
              </div>
            </div>
            <div v-if="inlineEditing === 'morning'" class="inline-card-editor" data-d1="inline-morning">
              <p class="inline-save-hint" data-d1="inline-save-status">{{ inlineSaveLabel() }}</p>
              <p class="muted">固定栏目：<strong>{{ morningExerciseLabel }}</strong></p>
              <div
                v-for="(group, gi) in form.morning_games"
                :key="group.group_id || (group as any)._tmp || `im-${gi}`"
                class="group-block"
              >
                <div class="group-head">
                  <el-tag size="small">
                    {{ group.group_kind === 'collective' ? '集体游戏组' : '自主游戏组（自选）' }}
                  </el-tag>
                  <el-button size="small" text type="danger" :disabled="inlineInputDisabled" @click="removeMorningGroup(gi); onInlineInput()">
                    移除该组
                  </el-button>
                </div>
                <div
                  v-for="(game, ggi) in group.games"
                  :key="game.game_id || (game as any)._tmp || `img-${gi}-${ggi}`"
                  class="game-row"
                >
                  <el-input
                    v-model="game.name"
                    placeholder="游戏名称"
                    :disabled="inlineInputDisabled"
                    :data-d1="`inline-morning-game-${gi}-${ggi}`"
                    @input="onInlineInput"
                  />
                  <el-button size="small" text type="danger" :disabled="inlineInputDisabled" @click="removeMorningGame(gi, ggi); onInlineInput()">
                    删除
                  </el-button>
                </div>
                <el-button size="small" :disabled="inlineInputDisabled" @click="addMorningGame(gi); onInlineInput()">
                  添加游戏
                </el-button>
                <div class="field-grid">
                  <div class="field">
                    <label>重点指导（游戏名称）</label>
                    <el-input v-model="group.focus_guidance" placeholder="填写本组游戏名称；晨间仅选一组填写" :disabled="inlineInputDisabled" data-d1="inline-morning-focus" @input="onInlineInput" />
                  </div>
                  <div class="field">
                    <label>{{ group.group_kind === 'collective' ? '集体目标' : '自选游戏目标（仅周计划使用，日计划 Word 不显示）' }}</label>
                    <el-input v-model="group.shared_objectives" type="textarea" :rows="2" :disabled="inlineInputDisabled" data-d1="inline-morning-objectives" @input="onInlineInput" />
                  </div>
                  <div class="field">
                    <label>指导要点</label>
                    <el-input v-model="group.guidance_points" type="textarea" :rows="2" :disabled="inlineInputDisabled" data-d1="inline-morning-guidance" @input="onInlineInput" />
                  </div>
                </div>
              </div>
              <p v-if="!form.morning_games.length" class="muted">暂无晨间游戏组（最多一个集体组与一个自主组）</p>
              <div class="row">
                <el-button
                  size="small"
                  :disabled="inlineInputDisabled || form.morning_games.some((g) => g.group_kind === 'collective')"
                  @click="addMorningGroup('collective'); onInlineInput()"
                >
                  添加集体游戏组
                </el-button>
                <el-button
                  size="small"
                  :disabled="inlineInputDisabled || form.morning_games.some((g) => g.group_kind === 'free_choice')"
                  @click="addMorningGroup('free_choice'); onInlineInput()"
                >
                  添加自主游戏组
                </el-button>
              </div>
            </div>
            <div v-else class="read-card-body">
            <p class="fixed-label">固定栏目：<strong>{{ morningExerciseLabel }}</strong></p>
            <div
              v-for="(group, gi) in form.morning_games"
              :key="group.group_id || (group as any)._tmp || `m-${gi}`"
              class="read-group"
              :data-d1="`read-morning-group-${gi}`"
            >
              <div class="read-group-head">
                <el-tag size="small">
                  {{ group.group_kind === 'collective' ? '集体游戏组' : '自主游戏组（自选）' }}
                </el-tag>
              </div>
              <p class="read-sub">游戏名称</p>
              <ul v-if="group.games.length" class="read-list">
                <li v-for="(game, ggi) in group.games" :key="game.game_id || (game as any)._tmp || `m-${gi}-${ggi}`">
                  {{ game.name || '（未填写游戏名称）' }}
                </li>
              </ul>
              <p v-else class="muted">（未填写游戏名称）</p>
              <div class="read-field">
                <span class="read-label">重点指导（游戏名称）</span>
                <p class="read-value">{{ group.focus_guidance || '（未填写）' }}</p>
              </div>
              <div class="read-field">
                <span class="read-label">{{ group.group_kind === 'collective' ? '集体目标' : '自选游戏目标（仅周计划使用）' }}</span>
                <p class="read-value">{{ group.shared_objectives || '（未填写）' }}</p>
              </div>
              <div class="read-field">
                <span class="read-label">指导要点</span>
                <p class="read-value">{{ group.guidance_points || '（未填写）' }}</p>
              </div>
            </div>
            <p v-if="!form.morning_games.length" class="muted">暂无晨间游戏组（最多一个集体组与一个自主组）</p>
            </div>
          </section>

          <section
            class="daily-pane"
            data-d1="layout-section-talk"
            :ref="(el) => setSectionEl('talk', el)"
          >
            <div class="read-title">
              <div>
                <p class="read-kicker">晨间谈话</p>
                <h3>晨间谈话</h3>
              </div>
              <div class="read-title-actions">
                <el-button
                  size="small"
                  text
                  type="primary"
                  :disabled="props.frozen || editDisabled"
                  data-d1="library-find-talk"
                  @click="openLibraryBrowser('talk')"
                >
                  从园本活动库查找
                </el-button>
                <el-button
                  size="small"
                  text
                  type="primary"
                  :disabled="inlineInputDisabled"
                  data-d1="inline-edit-talk"
                  @click="toggleInlineEdit('talk')"
                >
                  {{ inlineEditing === 'talk' ? '完成编辑' : '直接编辑' }}
                </el-button>
              </div>
            </div>
            <div v-if="inlineEditing === 'talk'" class="inline-card-editor" data-d1="inline-talk">
              <p class="inline-save-hint" data-d1="inline-save-status">{{ inlineSaveLabel() }}</p>
              <div class="field">
                <label>话题</label>
                <el-input v-model="form.morning_talk.topic" :disabled="inlineInputDisabled" data-d1="inline-talk-topic" @input="onInlineInput" />
              </div>
              <div class="field">
                <label>问题设计</label>
                <el-input v-model="form.morning_talk.questions" type="textarea" :rows="4" :disabled="inlineInputDisabled" data-d1="inline-talk-questions" @input="onInlineInput" />
              </div>
            </div>
            <div v-else class="read-card-body">
            <div class="read-field">
              <span class="read-label">话题</span>
              <p class="read-value">{{ form.morning_talk.topic || '（未填写）' }}</p>
            </div>
            <div class="read-field">
              <span class="read-label">问题设计</span>
              <p class="read-value">{{ form.morning_talk.questions || '（未填写）' }}</p>
            </div>
            </div>
          </section>

          <section
            class="daily-pane"
            data-d1="layout-section-group"
            :ref="(el) => setSectionEl('group', el)"
          >
            <div class="read-title">
              <div>
                <p class="read-kicker">集体活动</p>
                <h3>{{ form.group_activity.theme || '集体活动' }}</h3>
              </div>
              <div class="read-title-actions">
                <el-button
                  size="small"
                  text
                  type="primary"
                  :disabled="props.frozen || editDisabled"
                  data-d1="library-find-group"
                  @click="openLibraryBrowser('group')"
                >
                  从园本活动库查找
                </el-button>
                <el-button
                  size="small"
                  text
                  type="primary"
                  :disabled="inlineInputDisabled"
                  data-d1="inline-edit-group"
                  @click="toggleInlineEdit('group')"
                >
                  {{ inlineEditing === 'group' ? '完成编辑' : '直接编辑' }}
                </el-button>
              </div>
            </div>
            <div v-if="inlineEditing === 'group'" class="inline-card-editor" data-d1="inline-group">
              <p class="inline-save-hint" data-d1="inline-save-status">{{ inlineSaveLabel() }}</p>
              <div class="field">
                <label>活动主题</label>
                <el-input v-model="form.group_activity.theme" :disabled="inlineInputDisabled" data-d1="inline-group-theme" @input="onInlineInput" />
              </div>
              <div class="field">
                <label>目标</label>
                <el-input v-model="form.group_activity.objectives" type="textarea" :rows="splitFieldRows" :disabled="inlineInputDisabled" data-d1="inline-group-objectives" @input="onInlineInput" />
              </div>
              <div class="field">
                <label>准备</label>
                <el-input v-model="form.group_activity.preparation" type="textarea" :rows="splitFieldRows" :disabled="inlineInputDisabled" data-d1="inline-group-preparation" @input="onInlineInput" />
              </div>
              <div class="field-grid">
                <div class="field">
                  <label>重点</label>
                  <el-input v-model="form.group_activity.key_points" type="textarea" :rows="splitFieldRows" :disabled="inlineInputDisabled" data-d1="inline-group-key" @input="onInlineInput" />
                </div>
                <div class="field">
                  <label>难点</label>
                  <el-input v-model="form.group_activity.difficult_points" type="textarea" :rows="splitFieldRows" :disabled="inlineInputDisabled" data-d1="inline-group-difficult" @input="onInlineInput" />
                </div>
              </div>
              <div class="field">
                <label>过程</label>
                <el-input v-model="form.group_activity.process" type="textarea" :rows="6" :disabled="inlineInputDisabled" data-d1="inline-group-process" @input="onInlineInput" />
              </div>
            </div>
            <div v-else class="read-card-body">
            <div class="read-field">
              <span class="read-label">活动主题</span>
              <p class="read-value">{{ form.group_activity.theme || '（未填写）' }}</p>
            </div>
            <div class="read-field">
              <span class="read-label">目标</span>
              <p class="read-value">{{ form.group_activity.objectives || '（未填写）' }}</p>
            </div>
            <div class="read-field">
              <span class="read-label">准备</span>
              <p class="read-value">{{ form.group_activity.preparation || '（未填写）' }}</p>
            </div>
            <div class="read-field">
              <span class="read-label">重点</span>
              <p class="read-value">{{ form.group_activity.key_points || '（未填写）' }}</p>
            </div>
            <div class="read-field">
              <span class="read-label">难点</span>
              <p class="read-value">{{ form.group_activity.difficult_points || '（未填写）' }}</p>
            </div>
            <div class="read-field">
              <span class="read-label">过程</span>
              <pre v-if="splitProcessSegments.length" class="read-pre" data-d1="read-group-process"><span
                v-for="(segment, index) in splitProcessSegments"
                :key="`gp-${index}`"
                :class="{ 'diff-changed': segment.changed }"
              >{{ segment.text }}</span></pre>
              <p v-else class="read-value">（未填写）</p>
              <p
                v-if="splitProcessHasChanges"
                class="muted split-process-legend"
                data-d1="split-process-legend"
              >
                红色为实际替换或新增的一级环节；同文环节按索引区分，编号顺延保持原色
              </p>

              <div
                v-if="splitProcessStatusVisible"
                class="split-process-status"
                data-d1="split-process-status"
              >
                <p
                  v-if="splitFlow?.status === 'pending'"
                  class="muted"
                  data-d1="split-adapt-pending"
                >
                  {{ splitFlow?.message || '正在生成适龄修改…' }}
                </p>
                <p
                  v-else-if="splitRequirementNote"
                  class="warn"
                  data-d1="split-adapt-requirement"
                >
                  {{ splitRequirementNote }}
                </p>
                <p
                  v-else-if="splitFlow?.message"
                  class="muted"
                  data-d1="split-process-status-text"
                >
                  {{ splitFlow.message }}
                </p>

                <el-alert
                  v-if="splitReviewStale"
                  type="warning"
                  :closable="false"
                  class="section"
                  data-d1="split-adapt-stale"
                  title="当前集体活动已在拆分自动填入后修改，或原教案／计划内容已变化：此次适龄结果仅供只读查看，同意不会覆盖你的文字。"
                />
                <el-alert
                  v-if="splitAdoptError"
                  type="error"
                  :closable="false"
                  class="section"
                  data-d1="split-adapt-adopt-error"
                  :title="splitAdoptError"
                >
                  <el-button
                    v-if="splitAdoptPending"
                    size="small"
                    :loading="splitAdoptBusy"
                    data-d1="split-adapt-query-adopt"
                    @click="querySplitAdoptPending"
                  >
                    查询原采用回执
                  </el-button>
                </el-alert>
                <div
                  v-if="splitFlow?.status === 'ready'"
                  class="row split-process-actions"
                >
                  <el-button
                    type="primary"
                    size="small"
                    :loading="splitAdoptBusy"
                    :disabled="editDisabled || splitFlow?.applied || splitFlow?.requirementUnmet || splitReviewReverted || splitReviewStale || splitAdoptBusy || !!splitAdoptPending"
                    data-d1="split-adapt-accept"
                    @click="adoptSplitAdaptInline"
                  >
                    同意修改
                  </el-button>
                  <el-button
                    v-if="splitFlow?.requirementUnmet || splitReviewReverted"
                    size="small"
                    type="warning"
                    :disabled="editDisabled"
                    data-d1="split-adapt-requirement-retry"
                    @click="retrySplitAdapt"
                  >
                    重新生成适龄过程
                  </el-button>
                  <el-button
                    size="small"
                    :disabled="editDisabled"
                    data-d1="split-adapt-modify"
                    @click="modifySplitAdaptInline"
                  >
                    修改指定内容
                  </el-button>
                  <el-button
                    size="small"
                    :disabled="editDisabled || splitFlow?.applied || splitCancelStale"
                    data-d1="split-adapt-cancel"
                    @click="cancelSplitAdaptInline"
                  >
                    取消修改
                  </el-button>
                </div>
                <div
                  v-else-if="splitFlow?.status === 'failed' || splitFlow?.status === 'unknown'"
                  class="row split-process-actions"
                >
                  <el-button
                    size="small"
                    type="warning"
                    :disabled="editDisabled"
                    data-d1="split-process-retry"
                    @click="retrySplitAdapt"
                  >
                    {{ splitFlow?.status === 'unknown' ? '查询适龄结果' : '重新生成适龄过程' }}
                  </el-button>
                </div>
              </div>
              <el-alert
                v-if="splitStillWithoutAdaptation"
                type="warning"
                :closable="false"
                class="section"
                data-d1="split-saved-without-adaptation"
                title="当前过程仍与拆分基准相同：已保存的是草稿，尚未完成本园要求的教学调整。可重新调整或手工修改后再次保存。"
              />
            </div>
            </div>
          </section>

          <section
            class="daily-pane"
            data-d1="layout-section-post"
            :ref="(el) => setSectionEl('post', el)"
          >
            <div class="read-title">
              <div>
                <p class="read-kicker">集体活动后游戏</p>
                <h3>集体活动后游戏</h3>
              </div>
              <div class="read-title-actions">
                <el-button
                  size="small"
                  text
                  type="primary"
                  :disabled="props.frozen || editDisabled"
                  data-d1="library-find-post"
                  @click="openLibraryBrowser('post')"
                >
                  从园本活动库查找
                </el-button>
                <el-button
                  size="small"
                  text
                  type="primary"
                  :disabled="inlineInputDisabled"
                  data-d1="inline-edit-post"
                  @click="toggleInlineEdit('post')"
                >
                  {{ inlineEditing === 'post' ? '完成编辑' : '直接编辑' }}
                </el-button>
              </div>
            </div>
            <div v-if="inlineEditing === 'post'" class="inline-card-editor" data-d1="inline-post">
              <p class="inline-save-hint" data-d1="inline-save-status">{{ inlineSaveLabel() }}</p>
              <div
                v-for="(group, gi) in form.post_group_games"
                :key="group.group_id || (group as any)._tmp || `ip-${gi}`"
                class="group-block"
              >
                <div class="group-head">
                  <el-select v-model="group.context_kind" size="small" class="context-select" :disabled="inlineInputDisabled" @change="onInlineInput">
                    <el-option label="室内区域" value="area" />
                    <el-option label="户外" value="outdoor" />
                    <el-option label="专用室" value="special_room" />
                  </el-select>
                  <el-input v-if="group.context_kind === 'area'" v-model="group.area" size="small" class="area-input" placeholder="两个区域，用顿号分隔，如美工区、建构区" :disabled="inlineInputDisabled" data-d1="inline-post-area" @input="onInlineInput" />
                  <el-button size="small" text type="danger" :disabled="inlineInputDisabled" @click="removePostGroup(gi); onInlineInput()">
                    移除该组
                  </el-button>
                </div>
                <div
                  v-for="(game, ggi) in group.games"
                  :key="game.game_id || (game as any)._tmp || `ipg-${gi}-${ggi}`"
                  class="game-row"
                >
                  <el-input v-model="game.name" placeholder="游戏名称" :disabled="inlineInputDisabled" :data-d1="`inline-post-game-${gi}-${ggi}`" @input="onInlineInput" />
                  <el-button size="small" text type="danger" :disabled="inlineInputDisabled" @click="removePostGame(gi, ggi); onInlineInput()">
                    删除
                  </el-button>
                </div>
                <el-button size="small" :disabled="inlineInputDisabled" @click="addPostGame(gi); onInlineInput()">添加游戏</el-button>
                <div class="field-grid">
                  <div class="field">
                    <label>重点指导（区域名称）</label>
                    <el-input v-model="group.focus_guidance" placeholder="填写上述区域中的一个名称" :disabled="inlineInputDisabled" data-d1="inline-post-focus" @input="onInlineInput" />
                  </div>
                  <div class="field">
                    <label>目标</label>
                    <el-input v-model="group.objectives" type="textarea" :rows="2" :disabled="inlineInputDisabled" data-d1="inline-post-objectives" @input="onInlineInput" />
                  </div>
                  <div class="field">
                    <label>指导</label>
                    <el-input v-model="group.guidance" type="textarea" :rows="2" :disabled="inlineInputDisabled" data-d1="inline-post-guidance" @input="onInlineInput" />
                  </div>
                  <div class="field">
                    <label>支持策略</label>
                    <el-input v-model="group.support_strategy" type="textarea" :rows="2" :disabled="inlineInputDisabled" data-d1="inline-post-support" @input="onInlineInput" />
                  </div>
                </div>
              </div>
              <p v-if="!form.post_group_games.length" class="muted">暂无集体活动后游戏组</p>
              <el-button size="small" :disabled="inlineInputDisabled" data-d1="inline-add-post-group" @click="addPostGroup(); onInlineInput()">
                添加游戏组
              </el-button>
            </div>
            <div v-else class="read-card-body">
            <div
              v-for="(group, gi) in form.post_group_games"
              :key="group.group_id || (group as any)._tmp || `p-${gi}`"
              class="read-group"
              :data-d1="`read-post-group-${gi}`"
            >
              <div class="read-group-head">
                <el-tag size="small">{{ postContextLabel(group.context_kind) }}</el-tag>
                <span class="muted">{{ group.area || '（未填写区域名称）' }}</span>
              </div>
              <p class="read-sub">游戏名称</p>
              <ul v-if="group.games.length" class="read-list">
                <li v-for="(game, ggi) in group.games" :key="game.game_id || (game as any)._tmp || `p-${gi}-${ggi}`">
                  {{ game.name || '（未填写游戏名称）' }}
                </li>
              </ul>
              <p v-else class="muted">（未填写游戏名称）</p>
              <div class="read-field">
                <span class="read-label">重点指导（区域名称）</span>
                <p class="read-value">{{ group.focus_guidance || '（未填写）' }}</p>
              </div>
              <div class="read-field">
                <span class="read-label">目标</span>
                <p class="read-value">{{ group.objectives || '（未填写）' }}</p>
              </div>
              <div class="read-field">
                <span class="read-label">指导</span>
                <p class="read-value">{{ group.guidance || '（未填写）' }}</p>
              </div>
              <div class="read-field">
                <span class="read-label">支持策略</span>
                <p class="read-value">{{ group.support_strategy || '（未填写）' }}</p>
              </div>
            </div>
            <p v-if="!form.post_group_games.length" class="muted">暂无集体活动后游戏组</p>
            </div>
          </section>

          <section
            class="daily-pane"
            data-d1="layout-section-afternoon"
            :ref="(el) => setSectionEl('afternoon', el)"
          >
            <div class="read-title">
              <div>
                <p class="read-kicker">下午户外</p>
                <h3>下午户外</h3>
              </div>
              <div class="read-title-actions">
                <el-button
                  size="small"
                  text
                  type="primary"
                  :disabled="props.frozen || editDisabled"
                  data-d1="library-find-afternoon"
                  @click="openLibraryBrowser('afternoon')"
                >
                  从园本活动库查找
                </el-button>
                <el-button
                  size="small"
                  text
                  type="primary"
                  :disabled="inlineInputDisabled"
                  data-d1="inline-edit-afternoon"
                  @click="toggleInlineEdit('afternoon')"
                >
                  {{ inlineEditing === 'afternoon' ? '完成编辑' : '直接编辑' }}
                </el-button>
              </div>
            </div>
            <div v-if="inlineEditing === 'afternoon'" class="inline-card-editor" data-d1="inline-afternoon">
              <p class="inline-save-hint" data-d1="inline-save-status">{{ inlineSaveLabel() }}</p>
              <div class="field">
                <label>区域名称</label>
                <el-input v-model="form.afternoon_outdoor.area" placeholder="两个户外区域，用顿号分隔，如骑行、沙水池" :disabled="inlineInputDisabled" data-d1="inline-afternoon-area" @input="onInlineInput" />
              </div>
              <div
                v-for="(game, ggi) in form.afternoon_outdoor.games"
                :key="game.game_id || (game as any)._tmp || `ia-${ggi}`"
                class="game-row"
              >
                <el-input v-model="game.name" placeholder="游戏名称" :disabled="inlineInputDisabled" :data-d1="`inline-afternoon-game-${ggi}`" @input="onInlineInput" />
                <el-button size="small" text type="danger" :disabled="inlineInputDisabled" @click="removeAfternoonGame(ggi); onInlineInput()">
                  删除
                </el-button>
              </div>
              <el-button size="small" :disabled="inlineInputDisabled" data-d1="inline-add-afternoon-game" @click="addAfternoonGame(); onInlineInput()">
                添加游戏
              </el-button>
              <div class="field-grid">
                <div class="field">
                  <label>重点观察（区域名称）</label>
                  <el-input v-model="form.afternoon_outdoor.observation_focus" placeholder="填写上述户外区域中的一个名称" :disabled="inlineInputDisabled" data-d1="inline-afternoon-focus" @input="onInlineInput" />
                </div>
                <div class="field">
                  <label>目标</label>
                  <el-input v-model="form.afternoon_outdoor.objectives" type="textarea" :rows="2" :disabled="inlineInputDisabled" data-d1="inline-afternoon-objectives" @input="onInlineInput" />
                </div>
                <div class="field">
                  <label>指导</label>
                  <el-input v-model="form.afternoon_outdoor.guidance" type="textarea" :rows="2" :disabled="inlineInputDisabled" data-d1="inline-afternoon-guidance" @input="onInlineInput" />
                </div>
                <div class="field">
                  <label>支持策略</label>
                  <el-input v-model="form.afternoon_outdoor.support_strategy" type="textarea" :rows="2" :disabled="inlineInputDisabled" data-d1="inline-afternoon-support" @input="onInlineInput" />
                </div>
              </div>
            </div>
            <div v-else class="read-card-body">
            <div class="read-field">
              <span class="read-label">区域名称</span>
              <p class="read-value">{{ form.afternoon_outdoor.area || '（未填写区域名称）' }}</p>
            </div>
            <p class="read-sub">游戏名称</p>
            <ul v-if="form.afternoon_outdoor.games.length" class="read-list">
              <li v-for="(game, ggi) in form.afternoon_outdoor.games" :key="game.game_id || (game as any)._tmp || `a-${ggi}`">
                {{ game.name || '（未填写游戏名称）' }}
              </li>
            </ul>
            <p v-else class="muted">（未填写游戏名称）</p>
            <div class="read-field">
              <span class="read-label">重点观察（区域名称）</span>
              <p class="read-value">{{ form.afternoon_outdoor.observation_focus || '（未填写）' }}</p>
            </div>
            <div class="read-field">
              <span class="read-label">目标</span>
              <p class="read-value">{{ form.afternoon_outdoor.objectives || '（未填写）' }}</p>
            </div>
            <div class="read-field">
              <span class="read-label">指导</span>
              <p class="read-value">{{ form.afternoon_outdoor.guidance || '（未填写）' }}</p>
            </div>
            <div class="read-field">
              <span class="read-label">支持策略</span>
              <p class="read-value">{{ form.afternoon_outdoor.support_strategy || '（未填写）' }}</p>
            </div>
            </div>
          </section>

          <section
            class="daily-pane"
            data-d1="layout-section-reflection"
            :ref="(el) => setSectionEl('reflection', el)"
          >
            <div class="read-title">
              <div>
                <p class="read-kicker">一日反思</p>
                <h3>反思</h3>
              </div>
            </div>
            <pre v-if="form.reflection.trim()" class="read-pre" data-d1="read-reflection">{{ form.reflection }}</pre>
            <p v-else class="read-value">（未填写反思）</p>
            <div class="reflection-ai" data-d1="reflection-ai">
              <div class="read-field">
                <span class="read-label">今日活动情况或调整设想（教师输入）</span>
                <pre v-if="reflectionMaterials.trim()" class="read-pre" data-d1="read-reflection-materials">{{ reflectionMaterials }}</pre>
                <p v-else class="muted">（尚未记录今日情况；只写一句实际发生或下一步想做的即可发起）</p>
              </div>
              <p class="muted reflection-hint">
                已保存的日计划只作为原定安排；反思只依据教师写下的情况或设想，不把未观察的原话、儿童表现或原计划当作事实。生成成功后直接保存到本日一日反思并切换到该栏。
              </p>
              <div class="row">
                <template v-if="reflectionPending">
                  <el-button
                    size="small"
                    type="warning"
                    :loading="reflectionQuerying"
                    data-d1="reflection-query"
                    @click="queryReflectionCreate"
                  >
                    查询提交结果
                  </el-button>
                  <el-button
                    size="small"
                    type="danger"
                    :loading="reflectionBusy"
                    data-d1="reflection-resubmit"
                    @click="resubmitReflectionCreate"
                  >
                    重试原提交（同一请求）
                  </el-button>
                </template>
                <el-button
                  v-if="reflectionTask"
                  size="small"
                  :loading="reflectionQuerying"
                  data-d1="reflection-refresh"
                  @click="refreshReflectionTask"
                >
                  刷新任务
                </el-button>
                <el-button
                  v-if="reflectionGenerated?.state === 'pending'"
                  size="small"
                  type="success"
                  :loading="reflectionFillBusy"
                  :disabled="editDisabled || !!reflectionFillBlockedReason"
                  data-d1="reflection-fill-result"
                  @click="fillPendingReflection"
                >
                  填入生成的反思
                </el-button>
              </div>
              <el-alert
                v-if="reflectionTask"
                class="section"
                type="info"
                :closable="false"
                data-d1="reflection-task-status"
                :title="reflectionStatusText()"
              />
              <el-alert
                v-if="reflectionError"
                class="section"
                type="warning"
                :closable="false"
                data-d1="reflection-error"
                :title="reflectionError"
              />
            </div>
          </section>
        </div>
      </div>

      <AiTaskPanel
        v-if="plan"
        :plan-id="plan.id"
        ref="aiTaskPanelRef"
        :plan-grade="planGrade"
        :content-version="plan.current_content_version"
        :has-raw="hasRaw"
        :has-process="hasProcess"
        :has-split-baseline="typeof plan.content.split_baseline?.group_activity_process === 'string' && !!plan.content.split_baseline.group_activity_process.trim()"
        :frozen="props.frozen"
        :save-current="saveCurrent"
        :has-unsaved-changes="formDirtyForAi"
        :dialog-open="aiTaskDialogOpen"
        hide-other-row
        @update:dialogOpen="aiTaskDialogOpen = $event"
        @draft-active="aiTaskDraftActive = $event"
        @open-candidate="(id: string, taskType: TaskType, targetSection?: OtherSection | null) => openCandidate(id, taskType, false, undefined, targetSection ?? null)"
        @open-guidance="openGuidance"
        @other-generated="onOtherGenerated"
        @split-generated="onSplitGenerated"
        @adapt-updated="onAdaptUpdated"
        @reflection-updated="onReflectionUpdated"
        @action-start="onAiActionStart"
      />

      <div class="row footer">
        <span v-if="phase === 'conflict'" class="muted">请先处理上方的版本冲突</span>
        <span v-else class="muted">
          每栏可直接点「直接编辑」在卡片内修改，停止输入约 2.5 秒自动保存为新版本；也可用主操作「修改指定内容」定向处理，拆分用「拆分教案并修改」。AI 任务与版本历史见「任务」。
        </span>
      </div>
    </template>
      </div>
      <aside ref="actionsRailEl" class="editor-actions-rail" data-d1="editor-actions-rail" aria-label="日计划操作">
        <span class="rail-label">主操作</span>
        <el-button
          type="primary"
          :disabled="props.frozen"
          data-d1="start-split-from-rail"
          @click="startSplitFromRail"
        >
          {{ hasRaw ? '拆分教案并修改' : '填入原教案' }}
        </el-button>
        <el-button
          :disabled="props.frozen || !!layoutEditing"
          data-d1="open-generate-activities"
          @click="startGenerateActivities"
        >
          生成其他活动内容
        </el-button>
        <el-button
          class="reflection-entry-button"
          :disabled="props.frozen || !!layoutEditing"
          title="打开今日活动状况填写；填写实施材料后，在编辑器中点击“生成一日活动反思”"
          data-d1="open-generate-reflection"
          @click="startGenerateReflection"
        >
          填写今日活动状况（生成一日活动反思）
        </el-button>
        <el-button
          :disabled="props.frozen || !!layoutEditing"
          data-d1="open-modify"
          @click="openModifySection"
        >
          修改指定内容
        </el-button>
        <el-button
          :loading="phase === 'saving'"
          :disabled="editDisabled || phase === 'conflict' || !!layoutEditing"
          data-d1="manual-save"
          @click="manualSave"
        >
          保存
        </el-button>
        <el-button :disabled="props.frozen || !plan" data-d1="open-export" @click="exportOpen = true">
          导出 Word
        </el-button>
        <el-button type="danger" plain :disabled="props.frozen || editDisabled" data-d1="clear-current-plan" @click="clearConfirmOpen = true">
          清空当前日计划
        </el-button>
        <span class="rail-label">辅助</span>
        <label class="share-consent-toggle" data-d1="daily-share-toggle">
          <el-switch
            :model-value="dailyShareEnabled"
            :disabled="props.frozen || !dailyShareReady"
            aria-label="保存后自动分享到园本活动库"
            @change="toggleDailyShare"
          />
          <span>保存后自动分享园本活动库</span>
        </label>
        <p v-if="!dailyShareReady" class="muted share-consent-hint">正在读取分享设置…</p>
        <p v-else-if="dailyShareChoice === 'unset'" class="muted share-consent-hint">未开启：不会上传任何内容。</p>
        <p v-else class="muted share-consent-hint">
          {{ dailyShareEnabled ? '已同意：保存后自动更新同一活动，可随时关闭。' : '已关闭：不会自动上传。' }}
        </p>
        <p v-if="desktopPreferences.error.value" class="muted share-consent-hint">
          分享设置保存失败：{{ desktopPreferences.error.value }}
        </p>
        <el-button :disabled="props.frozen" data-d1="open-tasks" @click="tasksOpen = true">
          任务
        </el-button>
        <el-button
          v-if="dailyShareEnabled"
          :disabled="props.frozen || editDisabled || !plan || draftActive"
          data-d1="open-library-share"
          @click="openLibraryShare"
        >
          园本分享与撤回
        </el-button>
        <el-button :disabled="props.frozen" data-d1="back-calendar" @click="backToCalendar">
          日历与已保存计划
        </el-button>
      </aside>
    </div>

    <el-dialog
      :model-value="layoutModalOpen"
      :title="layoutDialogTitle"
      width="min(760px, 94vw)"
      :close-on-click-modal="false"
      append-to-body
      data-d1="layout-edit-dialog"
      @update:model-value="onLayoutDialogUpdate"
    >
      <div
        class="layout-dialog"
        data-d1="layout-dialog-body"
        @input.stop
        @change.stop
        @compositionstart="beginLayoutComposition"
        @compositionend="endLayoutComposition"
      >
        <el-alert
          v-if="layoutStale"
          type="warning"
          :closable="false"
          class="section"
          data-d1="layout-edit-stale"
          title="打开本栏编辑后页面内容已变化：确定填回已停用，请取消后重新打开，避免覆盖新内容。"
        />
        <p class="muted">
          这里编辑独立副本；点“确定填回草稿”只写入当前页面草稿，不会自动保存业务版本；取消保持打开前的内容。
        </p>

        <template v-if="layoutEditing === 'raw'">
          <div class="field">
            <label>原始教案</label>
            <el-input
              v-model="layoutDraft.raw"
              type="textarea"
              :rows="12"
              :disabled="editDisabled"
              data-d1="layout-input-raw"
              placeholder="可粘贴原始教案全文；留空即为空"
            />
          </div>
        </template>

        <template v-else-if="layoutEditing === 'morning'">
          <div
            v-for="(group, gi) in layoutDraft.form.morning_games"
            :key="group.group_id || (group as any)._tmp || `lm-${gi}`"
            class="group-block"
          >
            <div class="group-head">
              <el-tag size="small">
                {{ group.group_kind === 'collective' ? '集体游戏组' : '自主游戏组（自选）' }}
              </el-tag>
              <el-button
                size="small"
                text
                type="danger"
                :disabled="editDisabled"
                data-d1="layout-remove-morning-group"
                @click="removeLayoutMorningGroup(gi)"
              >
                移除该组
              </el-button>
            </div>
            <div
              v-for="(game, ggi) in group.games"
              :key="game.game_id || (game as any)._tmp || `lm-${gi}-${ggi}`"
              class="game-row"
            >
              <el-input
                v-model="game.name"
                placeholder="游戏名称"
                :disabled="editDisabled"
                data-d1="layout-morning-game-name"
              />
              <el-button
                size="small"
                text
                type="danger"
                :disabled="editDisabled"
                data-d1="delete-morning-game"
                @click="removeLayoutMorningGame(gi, ggi)"
              >
                删除
              </el-button>
            </div>
            <el-button size="small" :disabled="editDisabled" @click="addLayoutMorningGame(gi)">
              添加游戏
            </el-button>
            <div class="field-grid">
              <div class="field">
                <label>重点指导（游戏名称）</label>
                <el-input
                  v-model="group.focus_guidance"
                  placeholder="填写本组游戏名称；晨间仅选一组填写"
                  :disabled="editDisabled"
                />
              </div>
              <div class="field">
                <label>{{ group.group_kind === 'collective' ? '集体目标' : '自选游戏目标（仅周计划使用，日计划 Word 不显示）' }}</label>
                <el-input v-model="group.shared_objectives" type="textarea" :rows="2" :disabled="editDisabled" />
              </div>
              <div class="field">
                <label>指导要点</label>
                <el-input v-model="group.guidance_points" type="textarea" :rows="2" :disabled="editDisabled" />
              </div>
            </div>
          </div>
          <p v-if="!layoutDraft.form.morning_games.length" class="muted">
            暂无晨间游戏组（最多一个集体组与一个自主组）
          </p>
          <div class="row">
            <el-button
              size="small"
              :disabled="editDisabled || layoutDraft.form.morning_games.some((g) => g.group_kind === 'collective')"
              data-d1="layout-add-morning-collective"
              @click="addLayoutMorningGroup('collective')"
            >
              添加集体游戏组
            </el-button>
            <el-button
              size="small"
              :disabled="editDisabled || layoutDraft.form.morning_games.some((g) => g.group_kind === 'free_choice')"
              data-d1="layout-add-morning-free"
              @click="addLayoutMorningGroup('free_choice')"
            >
              添加自主游戏组
            </el-button>
          </div>
        </template>

        <template v-else-if="layoutEditing === 'talk'">
          <div class="field">
            <label>话题</label>
            <el-input v-model="layoutDraft.form.morning_talk.topic" :disabled="editDisabled" data-d1="layout-input-talk-topic" />
          </div>
          <div class="field">
            <label>问题设计</label>
            <el-input
              v-model="layoutDraft.form.morning_talk.questions"
              type="textarea"
              :rows="4"
              :disabled="editDisabled"
              data-d1="layout-input-talk-questions"
            />
          </div>
        </template>

        <template v-else-if="layoutEditing === 'group'">
          <div class="field">
            <label>活动主题</label>
            <el-input v-model="layoutDraft.form.group_activity.theme" :disabled="editDisabled" data-d1="layout-input-group-theme" />
          </div>
          <div class="field">
            <label>目标</label>
            <el-input
              v-model="layoutDraft.form.group_activity.objectives"
              type="textarea"
              :rows="splitFieldRows"
              :disabled="editDisabled"
              data-d1="layout-input-group-objectives"
            />
          </div>
          <div class="field">
            <label>准备</label>
            <el-input
              v-model="layoutDraft.form.group_activity.preparation"
              type="textarea"
              :rows="splitFieldRows"
              :disabled="editDisabled"
              data-d1="layout-input-group-preparation"
            />
          </div>
          <div class="field-grid">
            <div class="field">
              <label>重点</label>
              <el-input v-model="layoutDraft.form.group_activity.key_points" type="textarea" :rows="splitFieldRows" :disabled="editDisabled" />
            </div>
            <div class="field">
              <label>难点</label>
              <el-input
                v-model="layoutDraft.form.group_activity.difficult_points"
                type="textarea"
                :rows="splitFieldRows"
                :disabled="editDisabled"
              />
            </div>
          </div>
          <div class="field">
            <label>过程</label>
            <el-input
              v-model="layoutDraft.form.group_activity.process"
              type="textarea"
              :rows="6"
              :disabled="editDisabled"
              data-d1="layout-input-group-process"
            />
          </div>
        </template>

        <template v-else-if="layoutEditing === 'post'">
          <div
            v-for="(group, gi) in layoutDraft.form.post_group_games"
            :key="group.group_id || (group as any)._tmp || `lp-${gi}`"
            class="group-block"
          >
            <div class="group-head">
              <el-select v-model="group.context_kind" size="small" class="context-select" :disabled="editDisabled">
                <el-option label="室内区域" value="area" />
                <el-option label="户外" value="outdoor" />
                <el-option label="专用室" value="special_room" />
              </el-select>
              <el-input
                v-if="group.context_kind === 'area'"
                v-model="group.area"
                size="small"
                class="area-input"
                placeholder="两个区域，用顿号分隔，如美工区、建构区"
                :disabled="editDisabled"
                data-d1="layout-input-post-area"
              />
              <el-button
                size="small"
                text
                type="danger"
                :disabled="editDisabled"
                data-d1="layout-remove-post-group"
                @click="removeLayoutPostGroup(gi)"
              >
                移除该组
              </el-button>
            </div>
            <div
              v-for="(game, ggi) in group.games"
              :key="game.game_id || (game as any)._tmp || `lp-${gi}-${ggi}`"
              class="game-row"
            >
              <el-input v-model="game.name" placeholder="游戏名称" :disabled="editDisabled" data-d1="layout-post-game-name" />
              <el-button size="small" text type="danger" :disabled="editDisabled" data-d1="delete-post-game" @click="removeLayoutPostGame(gi, ggi)">
                删除
              </el-button>
            </div>
            <el-button size="small" :disabled="editDisabled" @click="addLayoutPostGame(gi)">添加游戏</el-button>
            <div class="field-grid">
              <div class="field">
                <label>重点指导（区域名称）</label>
                <el-input
                  v-model="group.focus_guidance"
                  placeholder="填写上述区域中的一个名称"
                  :disabled="editDisabled"
                />
              </div>
              <div class="field">
                <label>目标</label>
                <el-input v-model="group.objectives" type="textarea" :rows="2" :disabled="editDisabled" />
              </div>
              <div class="field">
                <label>指导</label>
                <el-input v-model="group.guidance" type="textarea" :rows="2" :disabled="editDisabled" />
              </div>
              <div class="field">
                <label>支持策略</label>
                <el-input v-model="group.support_strategy" type="textarea" :rows="2" :disabled="editDisabled" />
              </div>
            </div>
          </div>
          <p v-if="!layoutDraft.form.post_group_games.length" class="muted">暂无集体活动后游戏组</p>
          <el-button size="small" :disabled="editDisabled" data-d1="layout-add-post-group" @click="addLayoutPostGroup">
            添加游戏组
          </el-button>
        </template>

        <template v-else-if="layoutEditing === 'afternoon'">
          <div class="field">
            <label>区域名称</label>
            <el-input
              v-model="layoutDraft.form.afternoon_outdoor.area"
              placeholder="两个户外区域，用顿号分隔，如骑行、沙水池"
              :disabled="editDisabled"
              data-d1="layout-input-afternoon-area"
            />
          </div>
          <div
            v-for="(game, ggi) in layoutDraft.form.afternoon_outdoor.games"
            :key="game.game_id || (game as any)._tmp || `la-${ggi}`"
            class="game-row"
          >
            <el-input v-model="game.name" placeholder="游戏名称" :disabled="editDisabled" data-d1="layout-afternoon-game-name" />
            <el-button size="small" text type="danger" :disabled="editDisabled" data-d1="delete-afternoon-game" @click="removeLayoutAfternoonGame(ggi)">
              删除
            </el-button>
          </div>
          <el-button size="small" :disabled="editDisabled" data-d1="layout-add-afternoon-game" @click="addLayoutAfternoonGame">
            添加游戏
          </el-button>
          <div class="field-grid">
            <div class="field">
              <label>重点观察（区域名称）</label>
              <el-input
                v-model="layoutDraft.form.afternoon_outdoor.observation_focus"
                placeholder="填写上述户外区域中的一个名称"
                :disabled="editDisabled"
              />
            </div>
            <div class="field">
              <label>目标</label>
              <el-input v-model="layoutDraft.form.afternoon_outdoor.objectives" type="textarea" :rows="2" :disabled="editDisabled" />
            </div>
            <div class="field">
              <label>指导</label>
              <el-input v-model="layoutDraft.form.afternoon_outdoor.guidance" type="textarea" :rows="2" :disabled="editDisabled" />
            </div>
            <div class="field">
              <label>支持策略</label>
              <el-input
                v-model="layoutDraft.form.afternoon_outdoor.support_strategy"
                type="textarea"
                :rows="2"
                :disabled="editDisabled"
              />
            </div>
          </div>
        </template>

        <template v-else-if="layoutEditing === 'reflection'">
          <div class="field">
            <label>反思</label>
            <el-input
              v-model="layoutDraft.form.reflection"
              type="textarea"
              :rows="6"
              :disabled="editDisabled"
              data-d1="layout-input-reflection"
            />
          </div>
          <div class="field">
            <label>今日活动情况或调整设想（一句话即可，只写实际发生或下一步想做的）</label>
            <el-input
              v-model="layoutDraft.materials"
              type="textarea"
              :rows="4"
              maxlength="5000"
              show-word-limit
              placeholder="例如：今天集体活动时间偏紧，搭建游戏只进行了一轮；下次想先分组再交换。"
              :disabled="editDisabled"
              data-d1="reflection-materials"
            />
          </div>
        </template>
      </div>
      <template #footer>
        <div class="layout-dialog-actions">
          <el-button data-d1="layout-edit-cancel" @click="cancelLayoutEdit">取消</el-button>
          <el-button
            v-if="layoutEditing === 'reflection'"
            type="primary"
            data-d1="layout-generate-reflection"
            :disabled="!canGenerateReflectionFromLayout()"
            :title="layoutReflectionGenerateTitle()"
            @click="generateReflectionFromLayout"
          >
            生成一日活动反思
          </el-button>
          <el-button
            :type="layoutEditing === 'reflection' ? 'default' : 'primary'"
            data-d1="layout-edit-confirm"
            :disabled="layoutConfirmDisabled"
            @click="confirmLayoutEdit"
          >
            确定填回草稿
          </el-button>
        </div>
      </template>
    </el-dialog>

    <el-dialog
      v-model="modifyOpen"
      title="修改指定内容"
      width="min(720px, 94vw)"
      :close-on-click-modal="false"
      append-to-body
      data-d1="modify-dialog"
    >
      <p class="muted">
        选择栏目后直接填写修改要求，确认提交后由现有 AI 流程生成或修改该栏；进度在页面右下角显示，不弹任务窗口。
      </p>
      <div class="field">
        <label>选择栏目</label>
        <el-select v-model="modifySection" data-d1="modify-section-select">
          <el-option
            v-for="section in LAYOUT_SECTIONS"
            :key="section.key"
            :label="section.label"
            :value="section.key"
            :data-d1="`modify-pick-${section.key}`"
          />
        </el-select>
      </div>
      <div
        v-if="modifySection === 'group' && modifyProcessUnits.length"
        class="modify-process-target"
        data-d1="modify-process-target"
      >
        <div class="field">
          <label>过程处理范围</label>
          <el-select v-model="modifyProcessMode" data-d1="modify-process-mode">
            <el-option label="整段过程（自由输入）" value="free" />
            <el-option label="修改一个一级环节" value="modify" />
            <el-option label="新增一个一级环节" value="insert" />
          </el-select>
        </div>
        <div v-if="modifyProcessMode === 'modify'" class="field">
          <label>要修改的环节</label>
          <el-select
            v-model="modifyProcessIndex"
            placeholder="请选择环节"
            data-d1="modify-process-unit"
          >
            <el-option
              v-for="unit in modifyProcessUnits"
              :key="`modify-${unit.index}`"
              :label="processUnitLabel(unit)"
              :value="unit.index"
              :data-d1="`modify-process-unit-${unit.index}`"
            />
          </el-select>
        </div>
        <div v-else-if="modifyProcessMode === 'insert'" class="field">
          <label>新增位置</label>
          <el-select
            v-model="modifyProcessIndex"
            placeholder="请选择插入位置"
            data-d1="modify-process-unit"
          >
            <el-option label="放在最前" :value="0" data-d1="modify-process-unit-0" />
            <el-option
              v-for="unit in modifyProcessUnits"
              :key="`insert-${unit.index}`"
              :label="modifyInsertLabel(unit.index)"
              :value="unit.index"
              :data-d1="`modify-process-unit-${unit.index}`"
            />
          </el-select>
        </div>
        <p class="muted" data-d1="modify-process-basis">
          当前定位基准：{{ modifyProcessBaselineLabel }}。显式选择时只向供应商发送该环节、要求、年级和必要索引；其他环节与原文基线仅留在本机。
        </p>
      </div>
      <div class="read-field">
        <span class="read-label">当前栏目内容（只读）</span>
        <pre class="read-pre" data-d1="modify-current">{{ modifySectionText || '（未填写）' }}</pre>
      </div>
      <div class="field">
        <label>修改要求（可选：说明要改哪里、怎么改）</label>
        <el-input
          v-model="modifyInstruction"
          type="textarea"
          :rows="3"
          maxlength="500"
          show-word-limit
          data-d1="modify-instruction"
          placeholder="例如：保留原有事实和栏目结构，只调整语气与重点；不补写未发生的内容。"
        />
      </div>
      <p v-if="modifySection === 'raw'" class="muted">
        拆分原始教案请使用主操作「拆分教案并修改」。
      </p>
      <p v-if="!plan" class="muted">
        当前还是未保存草稿：手工编辑可直接使用；AI 生成与定向修改需先保存并创建当天计划。
      </p>
      <template #footer>
        <el-button data-d1="modify-cancel" @click="modifyOpen = false">取消</el-button>
        <el-button data-d1="modify-edit" @click="submitModifyEdit">手工编辑本栏</el-button>
        <el-button
          v-if="modifyAiMeta"
          type="primary"
          data-d1="modify-ai"
          :disabled="!plan || props.frozen"
          @click="submitModifyRequest"
        >
          提交修改{{ modifyAiMeta ? `（${modifyAiMeta.label}）` : '' }}
        </el-button>
      </template>
    </el-dialog>

    <el-dialog
      v-model="tasksOpen"
      title="任务"
      width="min(480px, 94vw)"
      :close-on-click-modal="false"
      append-to-body
      data-d1="tasks-dialog"
    >
      <p class="muted">
        AI 任务与版本历史集中在此入口；打开版本历史前会先处理未保存的当前草稿，回执与恢复操作不会自动重发。
      </p>
      <p v-if="!plan" class="muted" data-d1="tasks-draft-hint">
        当前是未保存草稿：先点主操作「保存」创建当天计划后，才能使用 AI 任务与版本历史。
      </p>
      <div class="row">
        <el-button
          data-d1="tasks-open-ai"
          :disabled="props.frozen || !plan"
          @click="openTasksAi"
        >
          AI 任务与历史
        </el-button>
        <el-button
          data-d1="tasks-open-history"
          :disabled="props.frozen || !plan || historyRestoreBlocked"
          @click="openTasksHistory"
        >
          版本历史
        </el-button>
      </div>
    </el-dialog>

    <ExportDialog
      v-if="plan"
      v-model:open="exportOpen"
      :plan-date="props.planDate"
      :plan-id="plan.id"
      :disabled="locked || props.frozen"
      :has-unsaved-changes="dirty"
      @busy="(value) => emit('export-busy', value)"
    />

    <CandidatePreview
      v-if="plan && candidateId"
      :open="candidateOpen"
      :plan-id="plan.id"
      :candidate-id="candidateId"
      :content-version="plan.current_content_version"
      :disabled="locked || props.frozen"
      :save-body="saveCurrent"
      :has-unsaved-changes="formDirtyForAi"
      :capture-epoch="captureEpoch"
      :inline="candidateInline"
      :inline-target="candidateInlineTarget"
      :target-section="candidateSection"
      :direct-adopt="candidateDirectAdopt"
      :split-adapt="splitFlow && splitFlow.splitCandidateId === candidateId ? splitFlow : null"
      @update:open="onCandidateOpen"
      @adopted="onCandidateAdopted"
      @draft-active="onCandidateDraft"
      @open-candidate="(next) => openCandidate(next, 'daily_process_adapt')"
      @open-regenerated="(next, type, targetSection) => openCandidate(next, type, true, undefined, targetSection ?? null)"
      @retry-split-adapt="retrySplitAdapt"
    />

    <HistoryPanel
      v-if="plan && historyOpen"
      v-model:open="historyOpen"
      :plan-id="plan.id"
      :content-version="plan.current_content_version"
      :disabled="props.frozen"
      :capture-epoch="captureEpoch"
      @restored="onHistoryRestored"
      @restore-state="(active) => (historyBusy = active)"
      @stale="onHistoryStale"
    />

    <LibraryShareDialog
      v-if="libraryShareOpen"
      :open="libraryShareOpen"
      :mode="libraryShareMode"
      :prefill="librarySharePrefill"
      :saved-content="plan?.content.adopted_content ?? {}"
      :plan-date="props.planDate"
      :current-grade="classGrade"
      :dirty="dirty"
      :frozen="props.frozen"
      @update:open="onLibraryShareOpen"
      @saved="onLibraryShared"
    />

    <LibraryBrowserDialog
      v-if="libraryBrowserOpen"
      :open="libraryBrowserOpen"
      :initial-section="libraryInitialSection"
      :current-grade="classGrade"
      :current-content="libraryCurrentContent"
      :frozen="props.frozen"
      @update:open="onLibraryBrowserOpen"
      @apply="applyLibraryToDraft"
      @request-update="openLibraryUpdate"
    />
  </div>
</template>

<style scoped>
.editor {
  --editor-toolbar-offset: 12px;
  --editor-sticky-top: calc(
    var(--editor-toolbar-offset) + var(--editor-toolbar-height, 56px) + 8px
  );
}
.toolbar {
  position: sticky;
  top: var(--editor-toolbar-offset);
  z-index: 6;
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  padding: 8px 0;
  border-bottom: 1px solid var(--kgm-border);
  background: var(--kgm-bg);
}
.toolbar-meta {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.editor-layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 210px;
  gap: 16px;
  align-items: start;
}
.editor-main {
  min-width: 0;
}
.editor-actions-rail {
  position: sticky;
  top: var(--editor-sticky-top);
  max-height: calc(100vh - var(--editor-sticky-top) - 12px);
  overflow-y: auto;
  overscroll-behavior: contain;
  scroll-margin-top: calc(var(--editor-sticky-top) + 4px);
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px;
  border: 1px solid var(--kgm-border);
  border-radius: 6px;
  background: var(--kgm-surface);
}
.editor-actions-rail .el-button {
  width: 100%;
  margin-left: 0;
}
/* The single read-only process keeps the scoped red token for changed or
   inserted current segments; no separate baseline/comparison copy exists. */
.diff-changed {
  color: var(--kgm-danger);
  font-weight: 600;
}
.split-process-legend {
  margin: 6px 0 0;
}
.split-process-status {
  margin-top: 10px;
}
.split-process-status .el-alert {
  margin-top: 8px;
}

.split-process-actions {
  margin-top: 8px;
}
.reflection-entry-button {
  height: auto;
  min-height: 32px;
  white-space: normal;
  line-height: 1.3;
  padding-top: 6px;
  padding-bottom: 6px;
}
.rail-label {
  color: var(--kgm-muted);
  font-size: 0.8rem;
}
.actions {
  display: flex;
  align-items: center;
  gap: 12px;
}
.section {
  margin-top: 16px;
}
.row {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-top: 12px;
  flex-wrap: wrap;
}
.meta {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 20px;
  color: var(--kgm-text);
  font-size: 0.9rem;
  align-items: center;
}
.fixed-label {
  margin: 0 0 12px;
}
.inline-card-editor {
  border: 1px solid var(--kgm-border);
  border-radius: 10px;
  padding: 12px 14px;
  margin: 8px 0 12px;
  background: var(--kgm-bg);
}
.inline-save-hint {
  margin: 0 0 10px;
  font-size: 12px;
  color: var(--kgm-accent);
}
.inline-card-editor .field,
.inline-card-editor .field-grid {
  margin-top: 8px;
}
.inline-card-editor .group-block {
  border: 1px dashed var(--kgm-border);
  border-radius: 8px;
  padding: 10px 12px;
  margin: 10px 0;
}
.group-block {
  border: 1px solid var(--kgm-border);
  border-radius: 4px;
  padding: 12px;
  margin-bottom: 12px;
  background: var(--kgm-bg);
}
.group-head {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 8px;
  flex-wrap: wrap;
}
.game-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}
.field-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 12px;
  margin-top: 8px;
}
.field {
  margin-top: 8px;
}
.field label {
  display: block;
  margin-bottom: 4px;
  color: var(--kgm-text);
  font-size: 0.85rem;
}
.context-select {
  width: 150px;
}
.area-input {
  width: 200px;
}
/* Left directory: labeled section buttons with an obvious selected state. */
.daily-book {
  display: grid;
  grid-template-columns: 220px minmax(0, 1fr);
  margin-top: 16px;
  border: 1px solid var(--kgm-border);
  border-radius: 12px;
  background: var(--kgm-surface);
  overflow: clip;
}
.daily-book-teleported {
  grid-template-columns: minmax(0, 1fr);
}
.daily-nav {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 14px 10px;
  background: var(--kgm-bg);
  border-right: 1px solid var(--kgm-border);
  min-width: 0;
  position: sticky;
  top: 8px;
  max-height: calc(100vh - 2rem);
  overflow-y: auto;
}
.daily-nav-in-rail {
  position: static;
  max-height: none;
  overflow: visible;
  border-right: 0;
  background: transparent;
  padding: 0;
}
.daily-nav-label {
  padding: 4px 10px 6px;
  color: var(--kgm-muted);
  font-size: 0.78rem;
}
.daily-nav-button {
  width: 100%;
  min-height: 42px;
  height: auto;
  margin-left: 0;
  justify-content: flex-start;
  white-space: normal;
  text-align: left;
}
.daily-nav-selected {
  font-weight: 600;
  box-shadow: inset 3px 0 0 var(--kgm-accent);
}
.daily-panes {
  min-width: 0;
}
.daily-doc-head {
  padding: 18px 20px 0;
  scroll-margin-top: calc(var(--editor-sticky-top) + 4px);
}
.daily-doc-head h3 {
  margin: 0;
  font-size: 1.15rem;
  font-weight: 600;
  color: var(--kgm-text);
}
.daily-doc-head .muted {
  margin: 4px 0 0;
}
.read-title-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}
.daily-doc-head .read-title-actions {
  margin-top: 8px;
}
.modify-section-list {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin: 10px 0 4px;
}
.modify-section-list .el-button {
  margin-left: 0;
}
.modify-process-target {
  margin-top: 10px;
  padding: 10px 12px;
  border: 1px dashed var(--kgm-border);
  border-radius: 6px;
}
.modify-process-target .muted {
  margin: 8px 0 0;
  line-height: 1.5;
}
.daily-pane {
  padding: 18px 20px;
  min-width: 0;
  scroll-margin-top: calc(var(--editor-sticky-top) + 4px);
}
.read-title {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 14px;
}
.read-title h3 {
  margin: 0;
  font-size: 1.05rem;
  font-weight: 600;
  color: var(--kgm-text);
  overflow-wrap: anywhere;
}
.read-kicker {
  margin: 0 0 2px;
  color: var(--kgm-muted);
  font-size: 0.78rem;
}
.read-field {
  margin-top: 12px;
}
.read-label {
  display: block;
  margin-bottom: 4px;
  color: var(--kgm-muted);
  font-size: 0.8rem;
}
.read-value {
  margin: 0;
  color: var(--kgm-text);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: break-word;
}
.read-pre {
  margin: 0;
  padding: 10px 12px;
  color: var(--kgm-text);
  background: var(--kgm-bg);
  border: 1px solid var(--kgm-border);
  border-radius: 4px;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: break-word;
  font-family: inherit;
  font-size: 0.9rem;
  line-height: 1.6;
}
.read-sub {
  margin: 10px 0 4px;
  color: var(--kgm-muted);
  font-size: 0.8rem;
}
.read-list {
  margin: 0;
  padding-left: 20px;
  color: var(--kgm-text);
  overflow-wrap: anywhere;
}
.read-group {
  margin-top: 12px;
  padding: 12px;
  border: 1px solid var(--kgm-border);
  border-radius: 4px;
  background: var(--kgm-bg);
}
.read-group-head {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.layout-dialog-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  flex-wrap: wrap;
}
@media (max-width: 1100px) {
  .editor-layout {
    grid-template-columns: minmax(0, 1fr);
  }
  .editor-actions-rail {
    /* Single column: the action group comes BEFORE the (very long) reading
       document, immediately visible on entering the plan. Same DOM nodes —
       only grid visual order changes; the wide rail is untouched. */
    order: -1;
    position: static;
    top: auto;
    max-height: none;
    overflow: visible;
    flex-direction: row;
    flex-wrap: wrap;
    align-items: center;
  }
  .editor-actions-rail .el-button {
    width: auto;
  }
}
@media (max-width: 760px) {
  .daily-book {
    grid-template-columns: clamp(150px, 34vw, 190px) minmax(0, 1fr);
    overflow: visible;
  }
  .daily-book-teleported {
    grid-template-columns: minmax(0, 1fr);
  }
  .daily-nav {
    flex-direction: column;
    flex-wrap: nowrap;
    border-right: 1px solid var(--kgm-border);
    border-bottom: 0;
    max-height: calc(100vh - 1rem);
    overflow-y: auto;
  }
  .daily-nav-in-rail {
    border-right: 0;
    max-height: none;
    overflow: visible;
  }
  .daily-nav-label,
  .daily-actions-label {
    width: auto;
  }
  .daily-nav-button {
    width: 100%;
    flex: 0 0 auto;
  }

  .daily-pane {
    padding: 14px;
  }
}
.share-consent-toggle {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 0.82rem;
  color: var(--kgm-text);
  min-height: 32px;
}
.share-consent-hint {
  font-size: 0.76rem;
  margin: 0 0 6px;
}
.footer {
  margin-top: 20px;
}
.reflection-hint {
  margin: 8px 0 4px;
  color: var(--kgm-muted);
  font-size: 0.82rem;
}
.conflict-body h4 {
  margin: 12px 0 6px;
}
.conflict-body .label {
  margin: 8px 0 4px;
  color: var(--kgm-text);
  font-size: 0.85rem;
}
.server-block {
  margin: 0;
  padding: 8px 10px;
  background: var(--kgm-bg);
  border: 1px solid var(--kgm-border);
  border-radius: 4px;
  white-space: pre-wrap;
  word-break: break-word;
  font-size: 0.8rem;
  max-height: 240px;
  overflow: auto;
}
</style>
