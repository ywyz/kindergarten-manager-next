<script setup lang="ts">
/**
 * WD4 shared workbench status view (home compact + backup detail full).
 * Pure presentation: all state/actions come from the single App controller.
 * Compact mode is one concise status line, the confirmed time and a keyboard
 * reachable detail entry; detail mode keeps explicit actions/disabled reasons
 * and the full notice. Confirmation dialogs capture their binding once, trap
 * focus, start on the safe cancel action, restore the trigger on Esc/cancel
 * and release the refresh hold on close/unmount.
 */
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import type { BackupWorkbenchView } from '../backupWorkbench'
import { WORKBENCH_ADR_NOTICE } from '../backupWorkbench'

const props = withDefaults(
  defineProps<{
    view: BackupWorkbenchView | null
    loading?: boolean
    readFailed?: boolean
    unsavedInput?: boolean
    compact?: boolean
    frozen?: boolean
    panelLocked?: boolean
    panelLockedReason?: string
    busyAction?: 'check' | 'consent' | 'empty' | null
    actionNotice?: string
    actionError?: string
  }>(),
  {
    loading: false,
    readFailed: false,
    unsavedInput: false,
    compact: false,
    frozen: false,
    panelLocked: false,
    panelLockedReason: '',
    busyAction: null,
    actionNotice: '',
    actionError: '',
  },
)

const emit = defineEmits<{
  (e: 'refresh'): void
  (e: 'check'): void
  (e: 'confirm-consent', binding: string): void
  (e: 'confirm-empty-root', binding: string): void
  (e: 'manual-backup'): void
  (e: 'open-settings'): void
  (e: 'open-detail'): void
  (e: 'hold-refresh', held: boolean): void
}>()

const confirmAction = ref<'consent' | 'empty_root' | null>(null)
const pendingBinding = ref('')
const pendingScopeCode = ref<string | null>(null)
const confirmPanel = ref<HTMLElement | null>(null)
const confirmSubmitButton = ref<HTMLButtonElement | null>(null)
const confirmCancelButton = ref<HTMLButtonElement | null>(null)
let triggerToRestore: HTMLElement | null = null

const view = computed(() => props.view)
const checking = computed(
  () =>
    props.view?.lastCheckState === 'checking' ||
    props.view?.lastCheckState === 'pending' ||
    props.view?.lastCheckState === 'retry_wait',
)
const baseDisabledReason = computed(() => {
  if (props.frozen) return '当前页面已冻结，暂不可操作。'
  if (props.panelLocked) {
    return props.panelLockedReason || '当前备份操作进行中，请稍候。'
  }
  if (props.loading) return '正在刷新状态，请稍候。'
  if (props.busyAction !== null) return '操作进行中，请稍候。'
  if (props.readFailed) return '状态读取失败，请先刷新状态。'
  if (!props.view) return '正在读取备份状态，暂不可操作。'
  if (checking.value) return '远端备份正在检查中，稍后会更新结果。'
  return ''
})
const checkDisabled = computed(
  () =>
    baseDisabledReason.value !== '' ||
    props.view?.actions.manualCheck.available !== true,
)
const checkDisabledReason = computed(
  () =>
    baseDisabledReason.value ||
    '当前状态不能检查远端备份；请先配置或完成维护。',
)
const consentDisabled = computed(
  () =>
    baseDisabledReason.value !== '' ||
    props.view?.actions.targetConsent.available !== true,
)
const consentDisabledReason = computed(
  () =>
    baseDisabledReason.value ||
    '当前状态不能确认目标许可；请先核对当前目标。',
)
const emptyRootDisabled = computed(
  () =>
    baseDisabledReason.value !== '' ||
    props.view?.actions.emptyTargetRoot.available !== true,
)
const emptyRootDisabledReason = computed(
  () =>
    baseDisabledReason.value ||
    '当前尚未满足空目录确认条件，请先重新检查远端目录。',
)
const manualBackupDisabled = computed(
  () =>
    baseDisabledReason.value !== '' ||
    props.view?.configured !== true,
)
const manualBackupDisabledReason = computed(
  () =>
    baseDisabledReason.value ||
    '尚未配置 WebDAV，无法进行 WebDAV 手动备份；仍可使用本地备份。',
)
const settingsDisabled = computed(
  () => props.frozen || props.panelLocked || props.loading,
)
const settingsDisabledReason = computed(
  () =>
    baseDisabledReason.value ||
    '当前暂不能打开备份设置，请稍后再试。',
)

const mainText = computed(() => {
  if (props.loading && !props.view) return '正在读取备份状态…'
  if (props.readFailed && !props.view) return '状态读取失败，当前待核对'
  return props.view?.mainText ?? '暂时无法读取备份状态'
})
const mainDetail = computed(() => {
  if (props.loading && !props.view) return '本机备份与恢复仍可使用。'
  if (props.readFailed && !props.view) {
    return '尚未确认当前备份状态；本机备份与恢复仍可用。'
  }
  if (props.view?.mainStatus === 'no_trusted_base') {
    return props.view.consented === true
      ? '尚无已核实的基准点；目标许可已记录，请重新检查或核对当前来源，不会自动发布。'
      : '尚无已核实的基准点；请先核对当前目标，不会自动发布。'
  }
  return props.view?.mainDetail ?? ''
})
const mainTimeText = computed(() => {
  const current = props.view
  if (!current) return '暂无可核实的成功记录'
  if (!current.lastConfirmedUploadAt) return '暂无可核实的成功记录'
  const trigger =
    current.lastConfirmedUploadTrigger === 'manual'
      ? '（手动）'
      : current.lastConfirmedUploadTrigger === 'scheduled'
        ? '（定时）'
        : ''
  return `${current.lastConfirmedUploadAt}${trigger}`
})
const compactTimeVisible = computed(() => {
  if (!props.view) return props.loading
  return props.view.available !== false && props.view.configured !== false
})
const parallelNotices = computed(() =>
  (props.view?.parallel ?? []).filter((item) => item.code !== 'unsaved_input'),
)
const nextStep = computed(() => {
  const status = props.view?.mainStatus ?? 'unavailable'
  if (props.readFailed) return '稍后刷新状态；本机备份与恢复仍可用。'
  if (props.view?.firstBackupRequired || status === 'first_backup_required') {
    return '点击“立即手动备份”完成首次备份；完成后核对上传结果。'
  }
  switch (status) {
    case 'maintenance_blocked':
      return '先查看保护说明；当前暂停写入。'
    case 'unconfigured':
      return '前往备份设置配置 WebDAV；本机备份仍可使用。'
    case 'no_trusted_base': {
      const current = props.view
      if (current?.actions.emptyTargetRoot.available === true) {
        return '当前空目录起点已核实，请确认空目录起点以重新检查。'
      }
      if (current?.actions.targetConsent.available === true) {
        return '核对当前目标并确认许可；确认后重新检查，不会自动发布。'
      }
      if (current?.consented === true) {
        return '目标许可已记录；请重新检查并核实目录完整为空，未核实前不会提供直接操作。'
      }
      return '请先重新检查并核对当前来源；相关确认只会在核对通过后提供。'
    }
    case 'upload_unknown':
      return '先核对上次上传结果；历史成功与未传修改会保留。'
    case 'diverged':
      return '分别保留两份后再处理；不要覆盖任何一边。'
    case 'external_clue':
      return '查看来源后重新检查；不会自动确认后继。'
    case 'remote_successor':
      return '先保存未保存输入，再按现有流程核对后续版本。'
    case 'local_unuploaded':
      return '立即手动备份；远端受阻时可另存本地。'
    case 'relation_unknown':
      return '重新检查或核对来源；需要时输入备份密码后重查。'
    case 'checking':
      return '可继续本机工作，稍后会自动刷新检查结果。'
    case 'offline':
      return '先继续本机工作；网络恢复后重新检查。'
    case 'uploading':
      return '可继续工作；上传中产生的新修改会另行显示。'
    case 'covered':
      return '可继续本机工作；其他电脑是否收到尚未确认。'
    default:
      return '稍后刷新状态；本机备份与恢复仍可用。'
  }
})
const disabledReason = computed(() => {
  if (baseDisabledReason.value) return baseDisabledReason.value
  if (showConsentAction.value && consentDisabled.value) {
    return consentDisabledReason.value
  }
  if (showEmptyRootAction.value && emptyRootDisabled.value) {
    return emptyRootDisabledReason.value
  }
  if (showCheckAction.value && checkDisabled.value) {
    return checkDisabledReason.value
  }
  if (showManualBackupAction.value && manualBackupDisabled.value) {
    return manualBackupDisabledReason.value
  }
  if (showSettingsAction.value && settingsDisabled.value) {
    return settingsDisabledReason.value
  }
  return ''
})

const checkLabel = computed(() => {
  if (props.busyAction === 'check') return '正在开始检查…'
  if (checking.value) return '正在检查远端备份…'
  return '重新检查远端备份'
})
const showUnsaved = computed(() => props.unsavedInput === true)
const showCheckAction = computed(
  () => props.view != null && props.view.configured === true,
)
const showConsentAction = computed(
  () =>
    props.view != null &&
    props.view.configured === true &&
    props.view.consented !== true,
)
const showEmptyRootAction = computed(
  () =>
    props.view != null &&
    props.view.configured === true &&
    props.view.consented === true &&
    !props.view.emptyRootConfirmed &&
    props.view.actions.emptyTargetRoot.available === true,
)
const showSettingsAction = computed(
  () =>
    props.view != null &&
    (props.view.configured === false ||
      props.view.mainStatus === 'unconfigured' ||
      props.view.mainStatus === 'no_trusted_base'),
)
const showManualBackupAction = computed(
  () =>
    props.view != null &&
    props.view.configured === true &&
    (props.view.firstBackupRequired ||
      props.view.mainStatus === 'first_backup_required' ||
      props.view.mainStatus === 'local_unuploaded'),
)
const detailFacts = computed(() => {
  const current = props.view
  if (!current) return []
  const facts: string[] = []
  if (current.lastLocalSaveAt) {
    facts.push(`本机当前档案最近保存：${current.lastLocalSaveAt}`)
  }
  if (current.hasTrustedBase) facts.push('当前目标已建立可信基准点')
  if (current.lastLocalBackupAt) {
    facts.push(`本地文件夹备份成功：${current.lastLocalBackupAt}`)
  }
  if (current.lastPlanSuccessAt) {
    facts.push(`自动计划成功：${current.lastPlanSuccessAt}`)
  }
  if (current.adoptedAt) {
    facts.push(`在本机恢复：${current.adoptedAt}`)
  }
  const checkTime = current.lastCheckCompletedAt ?? current.lastCheckAt
  if (checkTime) facts.push(`检查时间：${checkTime}`)
  if (
    checkTime ||
    current.lastCheckState !== 'not_started' ||
    current.lastCheckResult !== 'not_started'
  ) {
    facts.push(`检查结果：${current.lastCheckResultText}`)
  }
  if (current.lastFailure) {
    const when = current.lastFailure.at ? `${current.lastFailure.at} · ` : ''
    facts.push(`最近未完成：${when}${current.lastFailure.message}`)
  }
  return facts
})

function activeElementSafe(): HTMLElement | null {
  try {
    if (typeof document === 'undefined') return null
    return (document.activeElement as HTMLElement | null) ?? null
  } catch {
    return null
  }
}

function captureFocusTrigger(): HTMLElement | null {
  const active = activeElementSafe()
  return active && typeof active.focus === 'function' ? active : null
}

function isFocusInsideDialog(): boolean {
  const active = activeElementSafe()
  const panel = confirmPanel.value
  if (!active || !panel) return false
  if (typeof panel.contains === 'function') return panel.contains(active)
  return active === panel
}

function restoreTriggerFocus(): void {
  const target = triggerToRestore
  triggerToRestore = null
  if (!target || typeof target.focus !== 'function') return
  const connected = !('isConnected' in target) || target.isConnected !== false
  if (!connected) return
  try {
    target.focus()
  } catch {
    // A removed trigger has no focus target; never throw from cleanup.
  }
}

function closeConfirm(options: {
  restoreFocus?: boolean
  emitHold?: boolean
} = {}): void {
  const wasOpen = confirmAction.value !== null
  confirmAction.value = null
  pendingBinding.value = ''
  pendingScopeCode.value = null
  if (options.emitHold !== false && wasOpen) emit('hold-refresh', false)
  if (options.restoreFocus === true) restoreTriggerFocus()
  else triggerToRestore = null
}

function openConfirm(
  action: 'consent' | 'empty_root',
  binding: string,
): void {
  if (confirmAction.value) return
  triggerToRestore = captureFocusTrigger()
  pendingBinding.value = binding
  pendingScopeCode.value = props.view?.scopeCode ?? null
  confirmAction.value = action
  emit('hold-refresh', true)
  void nextTick(() => {
    if (confirmAction.value === action) {
      confirmCancelButton.value?.focus()
    }
  })
}

function openConsentConfirm(): void {
  if (consentDisabled.value) return
  const binding = props.view?.actions.targetConsent.binding
  if (!binding) return
  openConfirm('consent', binding)
}

function openEmptyRootConfirm(): void {
  if (emptyRootDisabled.value) return
  const binding = props.view?.actions.emptyTargetRoot.binding
  if (!binding) return
  openConfirm('empty_root', binding)
}

function submitConfirm(): void {
  const action = confirmAction.value
  const binding = pendingBinding.value
  if (!action || !binding || props.frozen) return
  const restore = isFocusInsideDialog()
  closeConfirm({ restoreFocus: restore })
  if (action === 'consent') emit('confirm-consent', binding)
  else emit('confirm-empty-root', binding)
}

function onConfirmKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') {
    event.preventDefault()
    event.stopPropagation?.()
    closeConfirm({ restoreFocus: true })
    return
  }
  if (event.key !== 'Tab') return
  const focusables = [
    confirmSubmitButton.value,
    confirmCancelButton.value,
  ].filter(
    (el): el is HTMLButtonElement => Boolean(el && !el.disabled),
  )
  if (!focusables.length) {
    event.preventDefault()
    return
  }
  const active = activeElementSafe()
  const index = focusables.indexOf(active as HTMLButtonElement)
  if (event.shiftKey) {
    if (index <= 0) {
      event.preventDefault()
      focusables[focusables.length - 1]?.focus()
    }
  } else if (index === -1 || index === focusables.length - 1) {
    event.preventDefault()
    focusables[0]?.focus()
  }
}

function onRefresh(): void {
  if (props.frozen || props.loading) return
  emit('refresh')
}

function onCheck(): void {
  if (checkDisabled.value) return
  emit('check')
}

function onManualBackup(): void {
  if (manualBackupDisabled.value) return
  emit('manual-backup')
}

function onOpenSettings(): void {
  if (settingsDisabled.value) return
  emit('open-settings')
}

function onOpenDetail(): void {
  if (props.frozen) return
  emit('open-detail')
}

function confirmStillValid(): boolean {
  const action = confirmAction.value
  if (!action) return true
  const current = props.view
  if (!current || current.available !== true) return false
  if ((current.scopeCode ?? null) !== pendingScopeCode.value) return false
  const offer =
    action === 'consent'
      ? current.actions.targetConsent
      : current.actions.emptyTargetRoot
  return (
    offer.available === true &&
    offer.binding !== null &&
    offer.binding === pendingBinding.value
  )
}

watch(
  () => [
    props.view?.available,
    props.view?.scopeCode,
    props.view?.actions.targetConsent.available,
    props.view?.actions.targetConsent.binding,
    props.view?.actions.emptyTargetRoot.available,
    props.view?.actions.emptyTargetRoot.binding,
  ] as const,
  () => {
    if (!confirmAction.value) return
    if (confirmStillValid()) return
    // A background refresh may invalidate the captured binding; close the
    // dialog without stealing focus unless focus is still inside it.
    const inside = isFocusInsideDialog()
    closeConfirm({ restoreFocus: inside })
  },
)

watch(
  () => props.frozen,
  (frozen) => {
    if (frozen && confirmAction.value) {
      closeConfirm({ restoreFocus: false })
    }
  },
)

onBeforeUnmount(() => {
  if (confirmAction.value) {
    confirmAction.value = null
    pendingBinding.value = ''
    pendingScopeCode.value = null
    emit('hold-refresh', false)
  }
  triggerToRestore = null
})
</script>

<template>
  <section
    class="backup-workbench-status"
    :class="{
      'is-compact': compact,
      'is-covered': view?.mainStatus === 'covered',
      'is-warning': view?.mainStatus !== 'covered',
    }"
    data-d1="backup-workbench-status"
    :aria-busy="loading ? 'true' : undefined"
  >
    <template v-if="compact">
      <div class="workbench-compact-row">
        <div class="workbench-compact-main">
          <strong data-d1="backup-workbench-main">{{ mainText }}</strong>
          <span
            v-if="compactTimeVisible"
            class="workbench-compact-time"
            data-d1="backup-workbench-main-time"
          >
            本机最近一次 WebDAV 备份成功：{{ mainTimeText }}
          </span>
        </div>
        <button
          type="button"
          class="workbench-link-button"
          data-d1="backup-workbench-detail-link"
          :disabled="frozen"
          @click="onOpenDetail"
        >
          查看详情
        </button>
      </div>
      <p
        v-if="readFailed"
        class="workbench-alert"
        role="status"
        data-d1="backup-workbench-read-failed"
      >
        状态读取失败，当前显示待核对。
      </p>
      <ul
        v-if="parallelNotices.length"
        class="workbench-parallel"
        data-d1="backup-workbench-parallel"
        aria-label="同时需要注意"
      >
        <li v-for="item in parallelNotices" :key="item.code">{{ item.text }}</li>
      </ul>
      <p
        v-if="showUnsaved"
        class="workbench-unsaved"
        role="status"
        data-d1="backup-workbench-unsaved"
      >
        还有输入未保存
      </p>
    </template>

    <template v-else>
      <header class="workbench-status-head">
        <div class="workbench-status-title">
          <strong data-d1="backup-workbench-main">{{ mainText }}</strong>
          <p
            v-if="mainDetail"
            class="workbench-status-detail"
            data-d1="backup-workbench-detail"
          >
            {{ mainDetail }}
          </p>
        </div>
        <button
          type="button"
          class="workbench-link-button"
          data-d1="backup-workbench-refresh"
          :disabled="frozen || loading"
          @click="onRefresh"
        >
          {{ loading ? '正在刷新…' : '刷新状态' }}
        </button>
      </header>

      <p
        v-if="readFailed"
        class="workbench-alert"
        role="status"
        data-d1="backup-workbench-read-failed"
      >
        状态读取失败，当前显示待核对；未沿用之前目标的成功或提示。
      </p>

      <div class="workbench-status-main-time">
        <span class="workbench-label">本机最近一次 WebDAV 备份成功</span>
        <span data-d1="backup-workbench-main-time">{{ mainTimeText }}</span>
      </div>

      <ul
        v-if="parallelNotices.length"
        class="workbench-parallel"
        data-d1="backup-workbench-parallel"
        aria-label="同时需要注意"
      >
        <li v-for="item in parallelNotices" :key="item.code">{{ item.text }}</li>
      </ul>

      <p
        v-if="showUnsaved"
        class="workbench-unsaved"
        role="status"
        data-d1="backup-workbench-unsaved"
      >
        还有输入未保存
        <span class="workbench-unsaved-note">未保存输入不会进入备份；离开时仍按原有未保存保护提示。</span>
      </p>

      <p class="workbench-next" data-d1="backup-workbench-next">
        <span class="workbench-label">下一步</span>
        <span>{{ nextStep }}</span>
      </p>

      <p
        v-if="actionNotice"
        class="workbench-action-notice"
        role="status"
        data-d1="backup-workbench-action-notice"
      >
        {{ actionNotice }}
      </p>
      <p
        v-if="actionError"
        class="workbench-action-error"
        role="alert"
        data-d1="backup-workbench-action-error"
      >
        {{ actionError }}
      </p>

      <div class="workbench-actions" role="group" aria-label="备份状态操作">
        <button
          v-if="showCheckAction"
          type="button"
          class="workbench-action"
          data-d1="backup-workbench-check"
          :disabled="checkDisabled"
          :title="checkDisabled ? checkDisabledReason : '读取远端目录，不会上传或恢复'"
          @click="onCheck"
        >
          {{ checkLabel }}
        </button>
        <button
          v-if="showConsentAction"
          type="button"
          class="workbench-action"
          data-d1="backup-workbench-consent"
          :disabled="consentDisabled"
          :title="consentDisabled ? consentDisabledReason : '确认当前目录许可'"
          @click="openConsentConfirm"
        >
          {{ busyAction === 'consent' ? '正在记录许可…' : '确认当前目标许可' }}
        </button>
        <button
          v-if="showEmptyRootAction"
          type="button"
          class="workbench-action"
          data-d1="backup-workbench-empty-root"
          :disabled="emptyRootDisabled"
          :title="emptyRootDisabled ? emptyRootDisabledReason : '确认完整空目录并建立起点'"
          @click="openEmptyRootConfirm"
        >
          {{ busyAction === 'empty' ? '正在确认空目录…' : '确认空目录起点' }}
        </button>
        <button
          v-if="showManualBackupAction"
          type="button"
          class="workbench-action is-primary"
          data-d1="backup-workbench-manual-backup"
          :disabled="manualBackupDisabled"
          :title="manualBackupDisabled ? manualBackupDisabledReason : '打开原有手动备份流程'"
          @click="onManualBackup"
        >
          立即手动备份
        </button>
        <button
          v-if="showSettingsAction"
          type="button"
          class="workbench-action"
          data-d1="backup-workbench-open-settings"
          :disabled="settingsDisabled"
          :title="settingsDisabled ? settingsDisabledReason : '查看备份设置'"
          @click="onOpenSettings"
        >
          前往备份设置
        </button>
      </div>

      <p
        v-if="disabledReason"
        class="workbench-disabled-reason"
        data-d1="backup-workbench-disabled-reason"
      >
        暂不可操作原因：{{ disabledReason }}
      </p>

      <dl
        v-if="detailFacts.length"
        class="workbench-facts"
        data-d1="backup-workbench-facts"
      >
        <template v-for="(fact, index) in detailFacts" :key="index">
          <dd :data-d1="`backup-workbench-fact-${index}`">{{ fact }}</dd>
        </template>
      </dl>

      <p class="workbench-time-note" data-d1="backup-workbench-time-note">
        时间按本机时区显示，版本先后以来源核对为准；恢复带入的“本机当前档案最近保存”可能为恢复前记录。
      </p>

      <p class="workbench-adr-notice" data-d1="backup-workbench-adr-notice">
        {{ WORKBENCH_ADR_NOTICE }}
      </p>
    </template>

    <div
      v-if="confirmAction"
      ref="confirmPanel"
      class="workbench-confirm-backdrop"
      data-d1="backup-workbench-confirm"
      role="dialog"
      aria-modal="true"
      :aria-label="confirmAction === 'consent' ? '确认当前目标许可' : '确认空目录起点'"
      @keydown="onConfirmKeydown"
    >
      <div class="workbench-confirm-panel">
        <h4>{{ confirmAction === 'consent' ? '确认当前目标许可' : '确认空目录起点' }}</h4>
        <p v-if="confirmAction === 'consent'">
          确认前请先核实该 WebDAV 目录的访问范围。确认后只记录当前目标的许可并重新检查，不会自动上传、下载或恢复。
        </p>
        <p v-else>
          请确认当前远端目录完整且为空，并且是你已核实访问范围的目录。确认后只建立起点并重新检查，不会自动上传；如果目录已有内容，请取消。
        </p>
        <p
          v-if="confirmAction === 'consent'"
          class="workbench-consent-notice"
          data-d1="backup-workbench-consent-notice"
        >
          {{ WORKBENCH_ADR_NOTICE }}
        </p>
        <div class="workbench-confirm-actions">
          <button
            ref="confirmSubmitButton"
            type="button"
            class="workbench-action is-primary"
            data-d1="backup-workbench-confirm-submit"
            :disabled="frozen"
            @click="submitConfirm"
          >
            {{ confirmAction === 'consent' ? '确认许可' : '确认空目录起点' }}
          </button>
          <button
            ref="confirmCancelButton"
            type="button"
            class="workbench-action"
            data-d1="backup-workbench-confirm-cancel"
            :disabled="frozen"
            @click="closeConfirm({ restoreFocus: true })"
          >
            取消
          </button>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.backup-workbench-status {
  border: 1px solid var(--el-border-color, #dcdfe6);
  border-radius: 8px;
  padding: 10px 12px;
  background: var(--el-bg-color, #fff);
  min-width: 0;
  font-size: 13px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.backup-workbench-status.is-compact {
  padding: 8px 10px;
  font-size: 12px;
  line-height: 1.4;
}
.backup-workbench-status.is-covered {
  border-color: var(--el-color-success-light-5, #b3e19d);
}
.workbench-compact-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
  min-width: 0;
}
.workbench-compact-main {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.workbench-compact-main strong {
  font-size: 1.02em;
}
.workbench-compact-time {
  color: var(--el-text-color-regular, #606266);
}
.workbench-status-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}
.workbench-status-title {
  min-width: 0;
  flex: 1 1 220px;
}
.workbench-status-title strong {
  font-size: 1.02em;
}
.workbench-status-detail {
  margin: 2px 0 0;
  color: var(--el-text-color-regular, #606266);
}
.workbench-link-button {
  border: 0;
  background: transparent;
  color: var(--el-color-primary, #409eff);
  cursor: pointer;
  padding: 2px 6px;
  min-height: 28px;
  font: inherit;
  text-decoration: underline;
  white-space: nowrap;
  flex: 0 0 auto;
}
.workbench-link-button:disabled,
.workbench-action:disabled {
  cursor: not-allowed;
  opacity: 0.55;
}
.workbench-link-button:focus-visible,
.workbench-action:focus-visible {
  outline: 2px solid var(--el-color-primary, #409eff);
  outline-offset: 2px;
}
.workbench-alert,
.workbench-action-error {
  color: var(--el-color-danger, #f56c6c);
  margin: 6px 0 0;
}
.workbench-action-notice,
.workbench-unsaved,
.workbench-next {
  margin: 6px 0 0;
}
.backup-workbench-status.is-compact .workbench-unsaved,
.backup-workbench-status.is-compact .workbench-parallel,
.backup-workbench-status.is-compact .workbench-alert {
  margin: 4px 0 0;
}
.workbench-unsaved {
  color: var(--el-color-warning-dark-2, #b88230);
  font-weight: 600;
}
.workbench-unsaved-note {
  display: block;
  font-weight: 400;
  color: var(--el-text-color-regular, #606266);
}
.workbench-label {
  font-weight: 600;
  margin-right: 6px;
}
.workbench-status-main-time {
  margin-top: 6px;
  display: flex;
  flex-wrap: wrap;
  gap: 4px 6px;
  align-items: baseline;
}
.workbench-parallel {
  margin: 6px 0 0;
  padding-left: 18px;
  color: var(--el-color-warning-dark-2, #b88230);
}
.workbench-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}
.workbench-action {
  border: 1px solid var(--el-border-color, #dcdfe6);
  border-radius: 6px;
  background: var(--el-fill-color-blank, #fff);
  color: var(--el-text-color-primary, #303133);
  padding: 4px 10px;
  min-height: 30px;
  cursor: pointer;
  font: inherit;
}
.workbench-action.is-primary {
  border-color: var(--el-color-primary, #409eff);
  background: var(--el-color-primary, #409eff);
  color: #fff;
}
.workbench-disabled-reason,
.workbench-time-note,
.workbench-adr-notice,
.workbench-facts {
  margin: 6px 0 0;
  color: var(--el-text-color-secondary, #909399);
  font-size: 0.92em;
}
.workbench-facts dd {
  margin: 0;
}
.workbench-confirm-backdrop {
  position: fixed;
  inset: 0;
  z-index: 3000;
  background: rgba(0, 0, 0, 0.35);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 12px;
}
.workbench-confirm-panel {
  max-width: min(520px, 94vw);
  max-height: 86vh;
  overflow: auto;
  background: var(--el-bg-color, #fff);
  color: var(--el-text-color-primary, #303133);
  border-radius: 10px;
  padding: 16px;
  box-shadow: 0 8px 28px rgba(0, 0, 0, 0.22);
}
.workbench-confirm-panel h4 {
  margin: 0 0 8px;
}
.workbench-consent-notice {
  color: var(--el-text-color-regular, #606266);
  font-size: 0.92em;
  margin: 8px 0 0;
}
.workbench-confirm-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  justify-content: flex-end;
  margin-top: 12px;
}
@media (max-width: 640px) {
  .workbench-status-head {
    flex-direction: column;
  }
  .workbench-actions {
    flex-direction: column;
    align-items: stretch;
  }
}
</style>
