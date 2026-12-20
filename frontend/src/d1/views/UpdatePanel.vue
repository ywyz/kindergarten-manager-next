<script setup lang="ts">
/**
 * D3-U update panel: discovery, download/verification and the explicit U2
 * install confirmation. Installation itself runs only after the reviewed
 * close handshake; the page never supplies a path, URL, PID or command.
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { cleanupUpdateStorage, getUpdateStorageStats } from '../bridge'
import {
  canCancelUpdate,
  canCheckUpdate,
  canDownloadUpdate,
  canInstallUpdate,
  canRetryUpdate,
  canSwitchUpdateChannel,
  effectiveInstallFailure,
  formatBytes,
  fullInstallerName,
  normalizeUpdateStorageResult,
  type UpdateStorageResult,
  installFailureHelperVersion,
  installFailureReason,
  installHandoffText,
  isInstallInProgress,
  isInstallRequested,
  isInstallUnresolved,
  updateChannelLabel,
  updateChannelNotice,
  unresolvedInstallCodeReason,
  updateErrorText,
  updatePhaseText,
  updateProgressText,
  updateStateLabel,
  updateTargetNeedsNewHelper,
  type UpdateChannel,
  type UpdateStatus,
} from '../update'

const props = defineProps<{
  open: boolean
  status: UpdateStatus | null
  frozen?: boolean
  operationBusy?: boolean
  switching?: boolean
  /** Render the same content inside a settings page instead of a dialog. */
  embedded?: boolean
}>()

const emit = defineEmits<{
  (e: 'update:open', value: boolean): void
  (e: 'check'): void
  (e: 'download'): void
  (e: 'cancel'): void
  (e: 'retry'): void
  (e: 'install'): void
  (e: 'switch-channel', channel: UpdateChannel): void
  (e: 'refresh'): void
}>()

const currentVersion = computed(() => props.status?.current?.version ?? '—')
const target = computed(() => props.status?.target)
const installedChannel = computed(() =>
  updateChannelLabel(
    props.status?.installed_channel ?? props.status?.current?.channel,
  ),
)
const checkChannel = computed<UpdateChannel>(() =>
  props.status?.check_channel === 'preview' ? 'preview' : 'stable',
)
const availableChannels = computed(
  () => props.status?.available_channels ?? ['stable'],
)
const channelSwitchDisabled = computed(
  () =>
    props.frozen
    || props.operationBusy === true
    || !canSwitchUpdateChannel(props.status),
)
const channelNotice = computed(() => updateChannelNotice(props.status))
const targetChannel = computed(() => updateChannelLabel(target.value?.channel))
const stateLabel = computed(() => updateStateLabel(props.status))
const errorText = computed(() => updateErrorText(props.status))
const progressText = computed(() => updateProgressText(props.status))
const progressPercent = computed(() => props.status?.progress.percent ?? 0)
const phaseText = computed(() => updatePhaseText(props.status))
const installRequested = computed(() => isInstallRequested(props.status))
const handoffText = computed(() => installHandoffText(props.status))
const downloadPhaseLocked = computed(() =>
  ['downloading', 'verifying'].includes(props.status?.state ?? ''),
)
const progressLockNotice = computed(() => {
  if (props.status?.state === 'downloading') {
    return '下载进行中：已保持本窗口打开；可点“取消下载”或等待完成。'
  }
  if (props.status?.state === 'verifying') {
    return '校验进行中：已保持本窗口打开；校验期间不能取消，请稍候。'
  }
  return ''
})
const showProgressSheet = computed(
  () =>
    target.value != null
    || ['downloading', 'verifying', 'ready', 'failed', 'cancelled'].includes(
      props.status?.state ?? '',
    ),
)
const installInProgress = computed(() => isInstallInProgress(props.status))
const installUnresolved = computed(() => isInstallUnresolved(props.status))
const unresolvedInstall = computed(() => {
  const raw = props.status?.unresolved_install
  if (!raw || typeof raw !== 'object') return null
  const targetVersion = typeof raw.target_version === 'string' ? raw.target_version : ''
  const code = typeof raw.code === 'string' ? raw.code : ''
  const updatedAt = typeof raw.updated_at === 'string' ? raw.updated_at : ''
  if (!targetVersion || !code || !updatedAt) return null
  return { targetVersion, code, updatedAt }
})
const installedChannelLabel = computed(() =>
  updateChannelLabel(
    props.status?.installed_channel ?? props.status?.current?.channel,
  ),
)
const recoveryInstaller = computed(() =>
  fullInstallerName(
    props.status?.installed_channel
      ?? props.status?.current?.channel
      ?? props.status?.check_channel,
  ),
)
const installStateLabel = computed(() => {
  if (installRequested.value) return '安装已请求（进行中）'
  if (installInProgress.value) return '独立更新器仍在运行'
  if (installUnresolved.value) return '上次安装结果待核对'
  if (props.status?.state === 'ready') return '已下载，尚未安装'
  return '未发起安装'
})
const closeNotice = ref('')
const lastInstallFailure = computed(() =>
  effectiveInstallFailure(props.status),
)
const lastInstallFailureReason = computed(() => {
  const failure = lastInstallFailure.value
  if (!failure) return ''
  const base = installFailureReason(failure.code)
  if (failure.code !== 'UPDATE_METADATA_INVALID' && failure.code !== 'UPDATE_INSTALL_HELPER_TOO_OLD') {
    return base
  }
  const version = installFailureHelperVersion(props.status)
  if (!version) return base
  return `当前安装的独立更新器（v${version}）已被确认不认识该目标版本编号。${base}`
})
const helperUpgradeRequired = computed(() =>
  updateTargetNeedsNewHelper(props.status),
)
const helperVersionText = computed(() => {
  const version = props.status?.helper_version
  return version ? `（v${version}）` : ''
})
const fullInstaller = computed(() =>
  fullInstallerName(target.value?.channel ?? props.status?.check_channel),
)
const showError = computed(() => props.status?.state === 'failed')
const showNoRelease = computed(() => props.status?.state === 'no_release')
const showIncomplete = computed(() => props.status?.state === 'incomplete')
const showSwitchUnknown = computed(
  () => props.status?.state === 'switch_unknown',
)
const downloadUnavailable = computed(
  () =>
    props.status?.state === 'available' &&
    props.status?.target != null &&
    props.status?.download_available === false &&
    !installInProgress.value &&
    !installUnresolved.value,
)
const unavailableTitle = computed(() => {
  switch (props.status?.install_block_reason) {
    case 'UPDATE_INSTALL_SOURCE_RUN':
      return '当前为源码运行：只能检查 GitHub 版本，不能下载或安装替换'
    case 'UPDATE_INSTALL_IDENTITY_UNAVAILABLE':
      return '当前安装身份无法确认：不能下载或安装替换'
    case 'UPDATE_INSTALL_LAYOUT_UNSUPPORTED':
      return '当前目录不是受管安装布局：请在完整安装包的安装目录中运行，或使用完整安装包手工安装'
    case 'UPDATE_INSTALL_HELPER_MISSING':
      return '此安装未包含独立更新器：无法在应用内安装，请使用完整安装包手工安装'
    case 'UPDATE_INSTALL_HELPER_UNCONFIGURED':
      return '独立更新器缺少发行信任配置：无法在应用内安装，请使用完整安装包手工安装'
    case 'UPDATE_INSTALL_HELPER_TRUST_MISMATCH':
      return '独立更新器信任配置与当前程序不一致：无法在应用内安装，请使用完整安装包手工安装'
    case 'UPDATE_INSTALL_APP_TRUST_UNCONFIGURED':
      return '当前安装缺少发行公钥：只能检查版本，请使用完整安装包手工安装'
    default:
      break
  }
  if (props.status?.error_code === 'UPDATE_ASSETS_MISSING') {
    return '发现新版，但该 Release 缺少固定更新清单或完整包'
  }
  if (props.status?.error_code === 'UPDATE_TRUST_UNCONFIGURED') {
    return '发现新版，但尚未配置发行公钥'
  }
  if (props.status?.error_code === 'UPDATE_PREVIEW_TRUST_PENDING') {
    return '发现预览版；下载与安装待签名清单和关闭交接审核后开放'
  }
  if (props.status?.install_block_reason === 'UPDATE_INSTALL_HELPER_TOO_OLD') {
    return `当前独立更新器${helperVersionText.value}不能识别本目标的版本编号；请使用完整安装程序 ${fullInstaller.value}`
  }
  if (props.status?.allow_install === false) {
    return '当前安装不支持应用内下载或安装；请继续使用当前版本或完整安装包手工安装'
  }
  return '发现新版，但当前暂不可安全下载'
})
const installBlocked = computed(
  () =>
    installInProgress.value
    || installUnresolved.value
    || (props.status?.state === 'ready'
      && props.status.install_available !== true),
)
const installBlockedTitle = computed(() => {
  if (installInProgress.value) {
    if (props.status?.install_reason === 'INSTALL_HELPER_ALIVE') {
      return '独立更新器仍在运行：请等待其完成，当前不会重复下载或安装；'
        + '请勿重复操作或手工覆盖安装，也不要启动 updates\\staging 中仅用于校验的副本程序。'
    }
    return '安装交接仍在进行；完成前不会重复下载或安装。'
  }
  if (installUnresolved.value) {
    return '上次安装结果尚未确认'
  }
  const reason = props.status?.install_state ?? ''
  if (reason === 'needs_review') {
    return '上次更新安装状态待核对：当前未开放再次安装。请保留现场并用完整安装包手工安装或联系维护者；程序和数据不会被自动回滚。'
  }
  if (reason === 'unknown') {
    return '上次安装结果尚未确认：为避免重复切换，当前未开放再次安装。请先核对安装记录或用完整安装包手工安装。'
  }
  if (reason === 'pending' || reason === 'bound' || reason === 'authorized') {
    return '安装交接仍在进行；完成前不会重复安装。'
  }
  if (reason === 'UPDATE_INSTALL_HELPER_TOO_OLD') {
    return `当前安装的独立更新器${helperVersionText.value}不能识别本目标的版本编号；应用内安装不会开始，当前程序、档案和数据未被替换。无需卸载或删除档案；建议先备份。请保留当前渠道档案，退出程序后用当前渠道的完整安装程序覆盖升级更新器，再重新检查预览；直接安装预览版时使用预览完整安装程序并作为独立档案处理。`
  }
  return '更新包已校验，但当前没有可用的安装交接；请关闭面板后重新打开，或用完整安装包手工安装。'
})
const unresolvedDetailLine = computed(() => {
  const summary = unresolvedInstall.value
  if (!summary) return ''
  return `旧目标版本：v${summary.targetVersion} · 旧安装时间（UTC）：${summary.updatedAt} · 底层原因码：${summary.code}`
})
const unresolvedReasonLine = computed(() => {
  const summary = unresolvedInstall.value
  return summary ? unresolvedInstallCodeReason(summary.code) : ''
})
const unresolvedGuidanceLine = '待核对的是上次安装，当前不会启动新的安装。检查更新仍可使用，但已暂停下载。'
const unresolvedRecoveryLine = `请保留安装目录、更新记录和备份，不要删除或改名安装目录。updates\\staging 中的程序只是校验副本，不要启动，避免重复下载同一更新。`
const unresolvedActionLine = computed(() =>
  `请先完整备份并退出应用，再用${installedChannelLabel.value}完整安装程序覆盖安装（覆盖原安装目录，${recoveryInstaller.value}），完成后重新打开应用（从桌面或开始菜单原快捷方式启动）并核对“已安装版本”。`,
)
const showUnconfigured = computed(
  () => props.status?.state === 'unconfigured' || props.status?.state === 'disabled',
)
const installAvailable = computed(
  () =>
    !props.frozen
    && props.operationBusy !== true
    && canInstallUpdate(props.status),
)
const confirmInstallOpen = ref(false)

function close(): void {
  if (downloadPhaseLocked.value) {
    closeNotice.value = progressLockNotice.value
    return
  }
  closeNotice.value = ''
  emit('update:open', false)
}

function requestInstall(): void {
  if (installAvailable.value) confirmInstallOpen.value = true
}

function confirmInstall(): void {
  confirmInstallOpen.value = false
  emit('install')
}

const storageResult = ref<UpdateStorageResult | null>(null)
const storageBusy = ref(false)
const storageError = ref('')
const storageLoaded = ref(false)
const storageConfirmOpen = ref(false)
let storageSeq = 0
let storageAlive = true

const storageActionBlocked = computed(
  () =>
    props.frozen
    || props.operationBusy === true
    || props.switching === true
    || ['checking', 'downloading', 'verifying'].includes(props.status?.state ?? '')
    || installRequested.value
    || installInProgress.value
    || installUnresolved.value,
)
const storageActive = computed(() => props.embedded && props.open)
const storageSummary = computed(() => storageResult.value?.summary ?? null)
const storageRemainingTotal = computed(() => {
  const summary = storageSummary.value
  return summary ? Math.max(0, summary.total_bytes - summary.cleaned_bytes) : 0
})
const storageRemainingCleanable = computed(() => {
  const summary = storageSummary.value
  return summary ? Math.max(0, summary.cleanable_bytes - summary.cleaned_bytes) : 0
})
const storageRemainingCleanableCount = computed(() => {
  const summary = storageSummary.value
  return summary ? Math.max(0, summary.cleanable_count - summary.cleaned_count) : 0
})
const storageCanClean = computed(
  () =>
    storageActive.value
    && !storageBusy.value
    && !storageActionBlocked.value
    && storageResult.value?.ok === true
    && storageResult.value?.available === true
    && storageResult.value?.busy !== true
    && storageResult.value?.failed !== true
    && storageSummary.value?.busy !== true
    && storageSummary.value?.failed !== true
    && storageRemainingCleanableCount.value > 0,
)

function storageReasonText(reason: string | null | undefined): string {
  switch (reason) {
    case 'UPDATE_STORAGE_BUSY':
      return '本地更新存储正忙，请稍后重试。'
    case 'UPDATE_STORAGE_FAILED':
      return '更新文件检查未完成，请稍后重试。'
    case 'UPDATE_STORAGE_INSTALL_UNRESOLVED':
      return '上次安装结果尚未确认。可以查看占用，但暂不可清理旧文件。'
    case 'UPDATE_STORAGE_UNAVAILABLE':
      return '当前安装环境暂不支持查看更新文件占用。'
    case 'BRIDGE_NOT_READY':
      return '宿主尚未就绪，请稍后重试。'
    case 'UPDATE_CLOSED':
    case 'HOST_UNAVAILABLE':
    case 'HOST_SWITCHING':
      return '当前无法处理本地更新存储，请稍后重试。'
    default:
      return '本地更新存储暂不可用，请稍后重试。'
  }
}

const storageMessage = computed(() => {
  const result = storageResult.value
  if (installUnresolved.value) {
    if (result && (!result.available || result.failed || result.summary?.failed)) {
      return storageReasonText(result.reason)
    }
    if (result && (result.busy || result.summary?.busy)) {
      return '更新或清理正在进行，请稍后重试。'
    }
    return '上次安装结果尚未确认。可以查看占用，但暂不可清理旧文件。'
  }
  if (!result) return ''
  if (!result.available || result.failed || result.summary?.failed) {
    return storageReasonText(result.reason)
  }
  if (result.busy || result.summary?.busy) {
    return '更新或清理正在进行，请稍后重试。'
  }
  if (result.ok && result.summary && result.summary.cleaned_count > 0) {
    return `已释放 ${formatBytes(result.summary.cleaned_bytes)}。`
  }
  return ''
})

async function refreshStorage(): Promise<void> {
  if (!storageActive.value || storageBusy.value) return
  const seq = ++storageSeq
  storageBusy.value = true
  storageError.value = ''
  try {
    const raw = await getUpdateStorageStats()
    if (!storageAlive || seq !== storageSeq) return
    storageResult.value = normalizeUpdateStorageResult(raw)
    storageLoaded.value = true
  } catch {
    if (!storageAlive || seq !== storageSeq) return
    storageResult.value = null
    storageLoaded.value = true
    storageError.value = '无法读取本地更新存储统计，请稍后重试。'
  } finally {
    if (storageAlive && seq === storageSeq) storageBusy.value = false
  }
}

function requestCleanupStorage(): void {
  if (!storageActive.value || !storageCanClean.value || storageBusy.value) return
  storageConfirmOpen.value = true
}

async function confirmCleanupStorage(): Promise<void> {
  if (
    !storageActive.value
    || !storageConfirmOpen.value
    || !storageCanClean.value
    || storageBusy.value
  ) {
    storageConfirmOpen.value = false
    return
  }
  storageConfirmOpen.value = false
  const seq = ++storageSeq
  storageBusy.value = true
  storageError.value = ''
  try {
    const raw = await cleanupUpdateStorage()
    if (!storageAlive || seq !== storageSeq) return
    storageResult.value = normalizeUpdateStorageResult(raw)
    storageLoaded.value = true
  } catch {
    if (!storageAlive || seq !== storageSeq) return
    storageError.value = '本地更新存储清理未完成，请稍后重试。'
  } finally {
    if (storageAlive && seq === storageSeq) storageBusy.value = false
  }
}

watch(storageActive, (active) => {
  if (!active) {
    storageSeq += 1
    storageBusy.value = false
    storageConfirmOpen.value = false
    return
  }
  void refreshStorage()
})
watch(storageActionBlocked, (blocked) => {
  if (blocked) storageConfirmOpen.value = false
})
onMounted(() => {
  if (storageActive.value) void refreshStorage()
})
onBeforeUnmount(() => {
  storageAlive = false
  storageSeq += 1
  storageConfirmOpen.value = false
})

function onDialogValue(value: boolean): void {
  if (props.embedded) return
  if (!value) close()
  else emit('update:open', true)
}

const shellProps = computed(() => {
  if (props.embedded) return {}
  return {
    'model-value': props.open,
    title: '应用更新',
    width: '900px',
    'close-on-click-modal': false,
    'close-on-press-escape': !downloadPhaseLocked.value,
    'show-close': !downloadPhaseLocked.value,
  }
})

function requestChannel(value: string | number | boolean | undefined): void {
  const channel = value === 'preview' ? 'preview' : 'stable'
  if (channel === checkChannel.value || channelSwitchDisabled.value) return
  emit('switch-channel', channel)
}
</script>

<template>
  <component
    :is="props.embedded ? 'div' : 'el-dialog'"
    v-bind="shellProps"
    data-d1="update-panel"
    @update:model-value="onDialogValue"
  >
    <div class="kgm-page-layout">
      <div class="kgm-page-main">
        <div class="kgm-sheet">
          <div class="kgm-sheet-header">应用更新</div>
          <div class="update-head sheet-note">
            <span>已安装版本：<strong>v{{ currentVersion }}</strong></span>
            <span class="muted">当前渠道：{{ installedChannel }}</span>
            <el-tag size="small" type="info">{{ stateLabel }}</el-tag>
          </div>
          <div class="kgm-preview-wrap">
            <table class="kgm-preview-table update-status-table" data-d1="update-status-table">
              <thead>
                <tr><th>项目</th><th>状态</th></tr>
              </thead>
              <tbody>
                <tr data-d1="update-status-installed">
                  <td>已安装版本</td>
                  <td>v{{ currentVersion }} · {{ installedChannel }}</td>
                </tr>
                <tr data-d1="update-status-channel">
                  <td>检查渠道</td>
                  <td>{{ updateChannelLabel(checkChannel) }}（检查偏好，不改变已安装版本）</td>
                </tr>
                <tr data-d1="update-status-state">
                  <td>当前状态</td>
                  <td>{{ stateLabel }}</td>
                </tr>
                <tr data-d1="update-status-progress">
                  <td>下载进度</td>
                  <td>{{ progressText || '未开始' }}</td>
                </tr>
                <tr data-d1="update-status-install">
                  <td>安装状态</td>
                  <td>{{ installStateLabel }}</td>
                </tr>
                <tr data-d1="update-status-operations">
                  <td>可用操作</td>
                  <td>
                    {{ canCheckUpdate(props.status) ? '检查' : '—' }}
                    {{ canDownloadUpdate(props.status) ? ' · 下载' : '' }}
                    {{ installAvailable ? ' · 安装（需再次确认）' : '' }}
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>

        <el-alert
          v-if="lastInstallFailure"
          type="warning"
          :closable="false"
          class="section"
          data-d1="update-last-install-failure"
          title="上次更新未完成"
        >
          <p data-d1="update-last-install-failure-summary">
            目标版本 <strong>v{{ lastInstallFailure.target_version }}</strong>
            · 当前版本 <strong>v{{ currentVersion }}</strong>
          </p>
          <p data-d1="update-last-install-failure-reason">
            {{ lastInstallFailureReason }}
          </p>
          <p class="muted" data-d1="update-last-install-failure-code">
            代码：{{ lastInstallFailure.code }}
          </p>
        </el-alert>

        <el-alert
          v-if="showUnconfigured"
          type="info"
          :closable="false"
          class="section"
          data-d1="update-unconfigured"
          :title="props.status?.reason === 'UPDATE_DISABLED_SOURCE_RUN'
            ? '当前为源码运行，未启用产品更新；不影响日计划手工使用。'
            : '更新渠道尚未配置；不会联网猜测地址，也不影响日计划手工使用。'"
        />

        <div v-if="target" class="kgm-sheet">
          <div class="kgm-sheet-header">新版本信息</div>
          <div class="release-meta" data-d1="update-target">
            <p><strong>新版本：v{{ target.version }}（{{ targetChannel }}）</strong></p>
            <p v-if="target.build_id" class="muted">构建 {{ target.build_id }} · 平台 {{ target.platform }}/{{ target.arch }}</p>
            <p v-if="target.package_size" class="muted">包大小：{{ formatBytes(target.package_size) }}</p>
          </div>
          <div class="release-notes">
            <h4>更新说明</h4>
            <pre data-d1="update-release-notes">{{ target.release_notes || '（无说明）' }}</pre>
          </div>
        </div>

        <div
          v-if="showProgressSheet"
          class="kgm-sheet"
          data-d1="update-progress-sheet"
        >
          <div class="kgm-sheet-header">下载与安装进度</div>
          <p class="sheet-note" data-d1="update-phase">{{ phaseText }}</p>
          <p class="sheet-note" data-d1="update-progress-text">{{ progressText }}</p>
          <el-progress
            :percentage="progressPercent"
            :status="props.status?.state === 'failed' ? 'exception' : undefined"
          />
          <p
            v-if="progressLockNotice"
            class="muted"
            data-d1="update-progress-lock"
          >
            {{ progressLockNotice }}
          </p>
          <p v-if="closeNotice" class="muted" data-d1="update-close-notice">
            {{ closeNotice }}
          </p>
        </div>

        <el-alert
          v-if="installRequested"
          type="info"
          :closable="false"
          class="section"
          data-d1="update-install-requested"
          :title="handoffText"
        />
        <el-alert
          v-else-if="props.status?.install_state === 'failed'
            || props.status?.install_state === 'revoked'"
          type="warning"
          :closable="false"
          class="section"
          data-d1="update-install-handoff"
          :title="handoffText"
        />

        <el-alert
          v-if="props.status?.state === 'ready' && !helperUpgradeRequired && !installUnresolved && !installInProgress"
          type="success"
          :closable="false"
          class="section"
          data-d1="update-ready"
          :title="props.status.install_available === true
            ? '完整包已下载并校验；尚未发起安装'
            : '完整包已下载并通过校验'"
        >
          <p>
            已下载不等于已安装。安装会先保存并关闭当前应用，旧进程退出后才切换程序目录，再用原数据根和凭据根启动新版。
            当前程序和数据尚未改动。
          </p>
          <p>仅下载不会安装；普通关闭或重启仍使用当前版本。需要点击“安装并重启”并再次确认才会替换程序。</p>
        </el-alert>

        <el-alert
          v-if="helperUpgradeRequired"
          type="warning"
          :closable="false"
          class="section"
          data-d1="update-helper-upgrade"
          title="当前独立更新器无法识别本目标的版本编号"
        >
          <p>
            当前安装的独立更新器{{ helperVersionText }}不能识别目标
            <strong>v{{ target?.version }}</strong> 的版本编号；应用内安装不会开始，当前程序、档案和数据未被替换。
          </p>
          <p>
            无需卸载应用或删除档案；建议先做一次完整备份。请保留当前渠道档案，退出程序后用当前渠道的完整安装程序覆盖升级更新器（正式版 KGNext-Windows-x64-Setup.exe；预览版 KGNext-Windows-x64-Preview-Setup.exe），再重新检查预览；直接安装预览版时使用预览完整安装程序，并把预览安装作为独立档案处理。
            不要重复下载或应用内安装。
          </p>
        </el-alert>

        <el-alert
          v-if="installBlocked && !installRequested"
          type="warning"
          :closable="false"
          class="section"
          data-d1="update-install-blocked"
          :title="installBlockedTitle"
        >
          <template v-if="installUnresolved">
            <p v-if="unresolvedDetailLine" data-d1="update-unresolved-detail">
              {{ unresolvedDetailLine }}
            </p>
            <p v-if="unresolvedReasonLine" data-d1="update-unresolved-reason">
              {{ unresolvedReasonLine }}
            </p>
            <p data-d1="update-unresolved-guidance">
              {{ unresolvedGuidanceLine }}
            </p>
            <p data-d1="update-unresolved-recovery">
              {{ unresolvedRecoveryLine }}
            </p>
            <p data-d1="update-unresolved-action">
              {{ unresolvedActionLine }}
            </p>
          </template>
          <p
            v-if="props.status?.install_result?.code"
            class="muted"
            data-d1="update-install-result-code"
          >
            安装结果：{{ props.status.install_result.status || '未知' }} ·
            {{ props.status.install_result.code }}
          </p>
          <p
            v-if="props.status?.install_reason"
            class="muted"
            data-d1="update-install-reason"
          >
            原因代码：{{ props.status.install_reason }}
          </p>
        </el-alert>

        <el-alert
          v-if="showError"
          type="error"
          :closable="false"
          class="section"
          data-d1="update-error"
          :title="errorText"
        />

        <el-alert
          v-if="props.status?.state === 'cancelled'"
          type="warning"
          :closable="false"
          class="section"
          data-d1="update-cancelled"
          title="下载已取消；未进入可安装状态"
        />

        <el-alert
          v-if="props.status?.state === 'up_to_date'"
          type="info"
          :closable="false"
          class="section"
          data-d1="update-up-to-date"
          title="已到该渠道最新版本"
        />

        <el-alert
          v-if="showNoRelease"
          type="info"
          :closable="false"
          class="section"
          data-d1="update-no-release"
          :title="`${updateChannelLabel(checkChannel)}渠道尚无 Release；不影响本地使用`"
        />

        <el-alert
          v-if="showSwitchUnknown"
          type="warning"
          :closable="false"
          class="section"
          data-d1="update-switch-unknown"
          title="切换结果待核对：宿主当前检查渠道和可下载目标未知，旧目标已暂停"
        />

        <el-alert
          v-if="showIncomplete"
          type="warning"
          :closable="false"
          class="section"
          data-d1="update-incomplete"
          title="预览渠道发布列表未取全；本次检查不完整，请稍后重新检查"
        />

        <el-alert
          v-if="downloadUnavailable"
          type="warning"
          :closable="false"
          class="section"
          data-d1="update-unavailable"
          :title="unavailableTitle"
        />

        <div v-if="storageActive" class="kgm-sheet section" data-d1="update-storage">
          <div class="kgm-sheet-header">更新文件</div>
          <div class="sheet-note">
            <p class="muted">
              只清理核验通过的更新缓存和旧程序。不会删除教师档案、照片或教师备份。
            </p>
            <div class="update-actions">
              <el-button
                data-d1="update-storage-refresh"
                :loading="storageBusy"
                :disabled="storageBusy"
                @click="refreshStorage"
              >
                刷新统计
              </el-button>
              <el-button
                type="primary"
                class="kgm-primary-action"
                data-d1="update-storage-clean"
                :disabled="!storageCanClean"
                @click="requestCleanupStorage"
              >
                清理旧文件
              </el-button>
            </div>
            <p
              v-if="storageError || storageMessage"
              class="muted"
              data-d1="update-storage-message"
            >
              {{ storageError || storageMessage }}
            </p>
            <table
              v-if="storageSummary"
              class="kgm-preview-table update-status-table"
              data-d1="update-storage-summary"
            >
              <tbody>
                <tr data-d1="update-storage-total">
                  <td>总占用</td>
                  <td>{{ formatBytes(storageRemainingTotal) }}</td>
                </tr>
                <tr data-d1="update-storage-cleanable">
                  <td>可清理</td>
                  <td>{{ formatBytes(storageRemainingCleanable) }}</td>
                </tr>
                <tr data-d1="update-storage-cleaned">
                  <td>本次已释放</td>
                  <td>{{ formatBytes(storageSummary.cleaned_bytes) }}</td>
                </tr>
              </tbody>
            </table>
            <p
              v-else-if="!storageBusy && storageLoaded && !storageError && !storageMessage"
              class="muted"
              data-d1="update-storage-unavailable"
            >
              未能读取本地更新存储信息，请稍后刷新。
            </p>
            <p class="muted" data-d1="update-storage-retain-note">
              已核验的旧程序副本会全部清理。需要旧版时，请自行从 GitHub Releases 下载。未安装的下载和已解决的失败缓存超过 7 天后才会清理。
            </p>
          </div>
        </div>
      </div>

      <aside class="kgm-page-rail" aria-label="更新操作">
        <div class="kgm-rail-panel">
          <h3 class="kgm-rail-title">操作</h3>
          <div class="channel-row" data-d1="update-channel">
            <span>检查渠道</span>
            <el-radio-group
              :model-value="checkChannel"
              :disabled="channelSwitchDisabled"
              data-d1="update-channel-group"
              @change="requestChannel"
            >
              <el-radio-button value="stable" data-d1="update-channel-stable">
                正式版
              </el-radio-button>
              <el-radio-button
                value="preview"
                :disabled="!availableChannels.includes('preview')"
                data-d1="update-channel-preview"
              >
                预览版
              </el-radio-button>
            </el-radio-group>
            <span class="muted">检查偏好；不改变已安装版本</span>
          </div>

          <el-alert
            v-if="props.switching"
            type="info"
            :closable="false"
            data-d1="update-switching"
            title="正在切换检查渠道；完成前已暂停检查、下载、安装和再次切换"
          />
          <el-alert
            v-if="channelNotice"
            type="info"
            :closable="false"
            data-d1="update-channel-notice"
            :title="channelNotice"
          />

          <el-button
            data-d1="update-check"
            :disabled="props.frozen || props.operationBusy || !canCheckUpdate(props.status)"
            :loading="props.status?.state === 'checking'"
            @click="emit('check')"
          >
            检查更新
          </el-button>
          <el-button
            v-if="canDownloadUpdate(props.status) && !props.operationBusy"
            type="primary"
            class="kgm-primary-action"
            data-d1="update-download"
            :disabled="props.frozen"
            @click="emit('download')"
          >
            下载更新
          </el-button>
          <el-button
            v-if="canCancelUpdate(props.status)"
            data-d1="update-cancel"
            :disabled="props.frozen"
            @click="emit('cancel')"
          >
            取消下载
          </el-button>
          <el-button
            v-if="canRetryUpdate(props.status) && !props.operationBusy"
            data-d1="update-retry"
            :disabled="props.frozen"
            @click="emit('retry')"
          >
            重试
          </el-button>
          <el-button
            v-if="installAvailable"
            type="primary"
            class="kgm-primary-action"
            data-d1="update-install"
            :disabled="props.frozen"
            @click="requestInstall"
          >
            安装并重启
          </el-button>
          <p
            v-if="installRequested"
            class="muted"
            data-d1="update-install-requested-note"
          >
            安装请求已发出：请勿重复点击，按系统提示完成关闭与重启。
          </p>
          <p
            v-else-if="props.status?.state === 'ready' && props.status.install_available === true && !installUnresolved && !installInProgress"
            class="muted"
            data-d1="update-downloaded-note"
          >
            已下载，尚未安装；需要再次确认才会替换程序。
          </p>

          <template v-if="showSwitchUnknown">
            <el-button
              data-d1="update-refresh"
              :disabled="props.frozen || props.operationBusy"
              @click="emit('refresh')"
            >
              只读刷新宿主状态
            </el-button>
            <el-button
              type="primary"
              class="kgm-primary-action"
              data-d1="update-recheck"
              :disabled="props.frozen || props.operationBusy"
              @click="emit('check')"
            >
              重新检查
            </el-button>
          </template>

          <el-button v-if="!props.embedded" data-d1="update-close" @click="close">关闭</el-button>
          <p class="muted">下载、安装和重启均按原有明确确认流程；打开本面板不会自动安装。</p>
        </div>
      </aside>
    </div>
  </component>

  <el-dialog
    v-model="confirmInstallOpen"
    title="确认安装更新"
    width="480px"
    :close-on-click-modal="false"
    data-d1="update-install-confirm"
  >
    <p>安装前会保存当前内容并关闭应用。确定现在安装并重启吗？</p>
    <p class="muted">
      独立更新器会先校验签名清单；若更新器无法识别本目标或校验失败，安装会在替换前停止，当前程序不会被替换。此时请重新运行本次发布的完整安装程序。
    </p>
    <template #footer>
      <el-button data-d1="update-install-cancel" @click="confirmInstallOpen = false">
        取消
      </el-button>
      <el-button type="primary" data-d1="update-install-confirm-button" @click="confirmInstall">
        确认安装并重启
      </el-button>
    </template>
  </el-dialog>

  <el-dialog
    v-model="storageConfirmOpen"
    title="确认清理旧文件"
    width="460px"
    :close-on-click-modal="false"
    data-d1="update-storage-confirm"
  >
    <p>
      预计清理 {{ formatBytes(storageRemainingCleanable) }}。清理前会重新核对文件，清理后不保留已核验的旧程序副本。不会删除教师档案、照片或教师备份。
    </p>
    <template #footer>
      <el-button data-d1="update-storage-confirm-cancel" @click="storageConfirmOpen = false">
        取消
      </el-button>
      <el-button
        type="primary"
        data-d1="update-storage-confirm-button"
        :disabled="!storageCanClean || storageBusy"
        @click="confirmCleanupStorage"
      >
        确认清理
      </el-button>
    </template>
  </el-dialog>
</template>


<style scoped>
.update-head {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.sheet-note {
  padding-top: 14px;
  padding-bottom: 14px;
}
.kgm-page-main .kgm-sheet + .kgm-sheet {
  margin-top: 12px;
}
.channel-row {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
  margin-top: 2px;
  flex-wrap: wrap;
}
.release-meta p {
  margin: 4px 0;
}
.release-notes {
  padding: 0 14px 12px;
}
.release-notes pre {
  margin: 0;
  padding: 8px 10px;
  background: var(--kgm-bg);
  border: 1px solid var(--kgm-border);
  border-radius: 4px;
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 180px;
  overflow: auto;
  font-size: 0.85rem;
}
.section {
  margin-top: 12px;
}
.update-actions {
  display: flex;
  gap: 8px;
  margin-top: 8px;
  flex-wrap: wrap;
}
.muted {
  color: var(--kgm-muted);
  font-size: 0.85rem;
}
.footer {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  flex-wrap: wrap;
}
</style>
