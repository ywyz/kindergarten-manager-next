<script setup lang="ts">
/**
 * First-launch connection wizard: AI provider, then an explicit WebDAV backup
 * choice.  In first-run mode it only collects drafts in memory; SetupView
 * applies them after the single profile initialization.  In replay mode it
 * loads the existing protected configuration and applies only explicit changes:
 * blank secret/password means keep, never clear.
 */
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { apiGet, ApiError } from '../client'
import type { AiConfig } from '../types'
import {
  aiDraftFromConfig,
  applyAiSetup,
  applyAutoSaveSetup,
  applyBackupSetup,
  baseUrlOrigin,
  applyWebdavSetup,
  webdavHost,
  LOCAL_BACKUP_DEFAULT_INTERVAL_HOURS,
  LOCAL_BACKUP_INTERVAL_OPTIONS,
  type AiSetupDraft,
  type LocalBackupSetupDraft,
  type LocalSetupResult,
  type SetupServicesResult,
  type WebdavSetupDraft,
} from '../setupOnboarding'
import {
  createBackupScheduleHost,
  createNextcloudHost,
  type BackupScheduleView,
  type WebdavConfigView,
} from '../backupMaintenance'
import { AUTO_SAVE_OPTIONS } from '../desktopPreferences'

const props = withDefaults(defineProps<{
  mode?: 'first-run' | 'replay'
  frozen?: boolean
  /** Replay applies explicit local changes to the existing profile. */
  profileId?: string
  /** First-run return to edit a failed draft without losing memory-only input. */
  initial?: SetupServicesResult | null
  /**
   * Optional Nextcloud component.  Defaults to available so source/legacy
   * callers keep working; the shell passes the real install-time
   * registration, and a fresh deselected setup never probes or mentions
   * Nextcloud.
   */
  nextcloudInstalled?: boolean
}>(), {
  mode: 'first-run',
  frozen: false,
  initial: null,
  nextcloudInstalled: true,
})

const emit = defineEmits<{
  (e: 'collected', value: SetupServicesResult): void
  (e: 'finished'): void
  (e: 'busy', value: boolean): void
}>()

const host = webdavHost()
const step = ref<'ai' | 'webdav'>('ai')
const initialAi = props.initial?.ai?.draft ?? null
const initialWebdav = props.initial?.webdav?.draft ?? null
const aiForm = reactive<AiSetupDraft>({
  ...aiDraftFromConfig(null),
  ...(initialAi ?? {}),
})
const aiExisting = ref<AiConfig | null>(null)
const aiLoading = ref(false)
const aiLoaded = ref(false)
const aiSkipped = ref(props.initial ? props.initial.ai === null : false)
const webdavDraft = reactive<WebdavSetupDraft>(
  initialWebdav
    ? { ...initialWebdav }
    : { enabled: false, url: '', username: '', password: '' },
)
const webdavExisting = ref<WebdavConfigView | null>(null)
const webdavAvailable = ref(true)
const webdavLoading = ref(false)
const webdavConfigStatus = ref<'loading' | 'ready' | 'unavailable' | 'error'>('loading')
const webdavConfigError = ref('')
const nextcloudHost = createNextcloudHost()
const nextcloudExisting = ref<WebdavConfigView | null>(null)
const nextcloudConfigStatus = ref<'loading' | 'ready' | 'unavailable' | 'error'>('loading')
const nextcloudConfigError = ref('')
const webdavChoice = ref<'unset' | 'yes' | 'no' | 'keep'>(
  initialWebdav ? 'yes' : props.initial ? 'no' : 'unset',
)
const initialLocal = props.initial?.local ?? null
const localBackup = reactive<LocalBackupSetupDraft>(
  initialLocal?.backup
    ? { ...initialLocal.backup }
    : {
        enabled: false,
        localTime: '02:00',
        intervalHours: LOCAL_BACKUP_DEFAULT_INTERVAL_HOURS,
        folderId: '',
        folderDisplay: '',
        encrypted: true,
        password: '',
        plaintextAcknowledged: false,
      },
)
const autoSaveMinutes = ref(initialLocal?.autoSaveMinutes ?? 5)
const autoSaveTouched = ref(initialLocal?.autoSaveMinutes !== undefined)
const autoSaveLoading = ref(false)
const autoSaveLoaded = ref(
  initialLocal?.autoSaveMinutes !== undefined || props.mode !== 'replay',
)
const autoSaveError = ref('')
const localBackupTouched = ref(Boolean(initialLocal?.backup))
const localBackupWasEnabled = ref(Boolean(initialLocal?.backup?.enabled))
const localBackupExisting = ref<BackupScheduleView | null>(null)
const localPlanState = ref<'loading' | 'ready' | 'unset' | 'error'>('loading')
const localPlanError = ref('')
const localBackupLoading = ref(false)
const localBackupError = ref('')
const scheduleHost = createBackupScheduleHost()
const errorText = ref('')
const applying = ref(false)
watch(
  applying,
  (value) => emit('busy', value),
  { immediate: true },
)
let aiRequestId = ''
let aiRequestSignature = ''
let replayAutoSaveApplied: number | null = null
let replayBackupAppliedSignature = ''
let disposed = false

const isReplay = computed(() => props.mode === 'replay')
// An omitted prop means a source/legacy caller that predates the optional
// component; only an explicit false (fresh deselected install) disables it.
const nextcloudAvailable = computed(() => props.nextcloudInstalled !== false)
const localBackupManagedElsewhere = computed(() =>
  localBackupExisting.value?.enabled === true
  && localBackupExisting.value.destination !== 'local',
)
const localBackupDestinationLabel = computed(() =>
  localBackupExisting.value?.destination === 'nextcloud'
    ? 'Nextcloud'
    : localBackupExisting.value?.destination === 'webdav'
      ? 'WebDAV'
      : '本地',
)
const webdavConfigured = computed(
  () => webdavExisting.value?.configured === true,
)
const nextcloudConfigured = computed(
  () => nextcloudExisting.value?.configured === true,
)
const webdavDraftTarget = computed(
  () => webdavChoice.value === 'yes',
)
const webdavCredentialsUnavailable = computed(
  () => webdavConfigured.value
    && webdavExisting.value?.passwordAvailable !== true,
)
const nextcloudCredentialsUnavailable = computed(
  () => nextcloudConfigured.value
    && nextcloudExisting.value?.passwordAvailable !== true,
)
const cloudTargetLabels = computed(() => {
  const labels: string[] = []
  if (webdavConfigured.value || webdavDraftTarget.value) {
    labels.push(
      webdavDraftTarget.value && !webdavConfigured.value
        ? 'WebDAV（正在配置）'
        : 'WebDAV',
    )
  }
  if (nextcloudConfigured.value) labels.push('Nextcloud')
  return labels
})
// Only a positive, successfully read absence of both targets justifies the
// local-backup recommendation.  Errors or an unavailable host stay unknown.
const noCloudBackupTargets = computed(() =>
  webdavConfigStatus.value === 'ready'
  && (!nextcloudAvailable.value || nextcloudConfigStatus.value === 'ready')
  && !webdavConfigured.value
  && !nextcloudConfigured.value
  && !webdavDraftTarget.value,
)
const cloudTargetMessage = computed(() => {
  if (!cloudTargetLabels.value.length) return ''
  const plan = localBackupExisting.value?.enabled
    ? `当前自动备份计划使用${localBackupDestinationLabel.value}`
    : '当前未启用自动备份计划'
  return `已配置 ${cloudTargetLabels.value.join('、')} 账户；${plan}。仍可有意选择本地备份，不会修改原云配置。`
})
const localBackupWillSave = computed(() =>
  localBackupTouched.value
  && !localBackupManagedElsewhere.value
  && (
    Boolean(initialLocal?.backup)
    || localBackup.enabled
    || localBackupWasEnabled.value
  ),
)
const localBackupNeedsPassword = computed(() =>
  !localBackupWasEnabled.value
  || localBackupExisting.value?.encrypted !== true,
)
const aiChanged = computed(() => {
  const existing = aiExisting.value
  if (!existing) return true
  return (
    aiForm.baseUrl !== (existing.base_url || '')
    || aiForm.model !== (existing.model || '')
    || aiForm.secret !== ''
  )
})
const aiNeedsSecret = computed(() => {
  if (!isReplay.value) return true
  const existing = aiExisting.value
  if (!existing?.has_secret) return true
  return baseUrlOrigin(aiForm.baseUrl) !== baseUrlOrigin(existing.base_url || '')
})
const aiReady = computed(() =>
  !aiSkipped.value
  && aiForm.baseUrl.trim() !== ''
  && aiForm.model.trim() !== ''
  && (!aiNeedsSecret.value || aiForm.secret !== ''),
)
const webdavNeedsPassword = computed(() => {
  const existing = webdavExisting.value
  if (!existing?.configured || !existing.passwordAvailable) return true
  return (
    webdavDraft.url !== (existing.url || '')
    || webdavDraft.username !== (existing.username || '')
  )
})
const webdavWillWrite = computed(() => {
  if (webdavChoice.value !== 'yes') return false
  const existing = webdavExisting.value
  if (!existing?.configured) return true
  return (
    webdavDraft.url !== (existing.url || '')
    || webdavDraft.username !== (existing.username || '')
    || webdavDraft.password !== ''
  )
})
const webdavReady = computed(() => {
  if (webdavChoice.value === 'keep' || webdavChoice.value === 'no') return true
  if (webdavChoice.value !== 'yes') return false
  return (
    webdavDraft.url.trim() !== ''
    && webdavDraft.username.trim() !== ''
    && (!webdavWillWrite.value || !webdavNeedsPassword.value || webdavDraft.password !== '')
  )
})
const existingAiText = computed(() => {
  const value = aiExisting.value
  if (!value) return ''
  if (value.has_secret) {
    return `已检测到现有 AI 配置（版本 ${value.ai_config_version}）。留空密钥表示继续使用已保存密钥，不会清除。`
  }
  if (value.configured) {
    return '现有 AI 配置缺少本机可用密钥；如需继续使用 AI，请重新填写密钥。'
  }
  return '尚未保存完整的 AI 配置。'
})
const webdavChoiceNoLabel = computed(() =>
  webdavExisting.value?.configured ? '暂不更改，保留现有 WebDAV 配置' : '暂不配置 WebDAV 备份',
)

function markAutoSave(): void {
  autoSaveTouched.value = true
}

function markLocalBackup(): void {
  localBackupTouched.value = true
  localBackupError.value = ''
}

function onLocalBackupEnabled(value: boolean | string | number): void {
  localBackup.enabled = value === true
  markLocalBackup()
}

function onLocalBackupEncryption(value: string | number | boolean): void {
  localBackup.encrypted = value === 'password'
  localBackup.password = ''
  localBackup.plaintextAcknowledged = false
  markLocalBackup()
}

async function chooseLocalBackupFolder(): Promise<void> {
  if (
    props.frozen
    || localBackupLoading.value
    || localPlanState.value === 'error'
  ) return
  localBackupError.value = ''
  localBackupLoading.value = true
  try {
    const folder = await scheduleHost.chooseBackupScheduleFolder()
    if (disposed) return
    // A canceled native dialog is not a selection: keep the previous folder
    // and the rest of the form exactly as the teacher left them.
    if (!folder.folderId && !folder.displayName) return
    localBackup.folderId = folder.folderId
    localBackup.folderDisplay = folder.displayName
    localBackup.enabled = true
    markLocalBackup()
  } catch (error) {
    if (disposed) return
    localBackupError.value = `选择本地备份文件夹失败：${errorMessage(error)}`
  } finally {
    if (!disposed) localBackupLoading.value = false
  }
}

async function loadLocalBackup(): Promise<void> {
  localBackupLoading.value = true
  localPlanError.value = ''
  localPlanState.value = 'loading'
  try {
    const current = await scheduleHost.getBackupSchedule()
    if (disposed) return
    localBackupExisting.value = current
    localBackupWasEnabled.value = current.enabled
    localPlanState.value = current.enabled ? 'ready' : 'unset'
    if (initialLocal?.backup) return
    if (current.enabled) {
      localBackup.enabled = true
      localBackup.localTime = current.local_time || '02:00'
      localBackup.intervalHours = current.interval_hours
        || LOCAL_BACKUP_DEFAULT_INTERVAL_HOURS
      localBackup.folderDisplay = current.folder_display ?? ''
      localBackup.encrypted = current.encrypted
      localBackup.plaintextAcknowledged = !current.encrypted
    } else {
      localBackup.localTime = current.local_time || '02:00'
      if (isReplay.value) {
        // Replay shows the current preferred interval even while disabled;
        // first-run keeps the requested one-hour local default.
        localBackup.intervalHours = current.interval_hours
          || LOCAL_BACKUP_DEFAULT_INTERVAL_HOURS
      }
      localBackup.encrypted = current.encrypted
      localBackup.plaintextAcknowledged = !current.encrypted
    }
  } catch (error) {
    if (disposed) return
    localPlanState.value = 'error'
    localPlanError.value = `读取现有自动备份计划失败：${errorMessage(error)}`
  } finally {
    if (!disposed) localBackupLoading.value = false
  }
}

async function loadReplayAutoSave(): Promise<void> {
  if (!isReplay.value || initialLocal?.autoSaveMinutes !== undefined) return
  autoSaveLoading.value = true
  autoSaveError.value = ''
  try {
    const value = await apiGet<{ autoSaveMinutes?: number }>(
      '/api/local/todos/desktop-preferences',
    )
    if (disposed) return
    if (typeof value.autoSaveMinutes === 'number') {
      autoSaveMinutes.value = value.autoSaveMinutes
    }
    autoSaveLoaded.value = true
  } catch (error) {
    if (disposed) return
    autoSaveLoaded.value = false
    autoSaveError.value = `读取现有自动保存设置失败：${errorMessage(error)}`
  } finally {
    if (!disposed) autoSaveLoading.value = false
  }
}

function validLocalTime(value: string): boolean {
  const match = /^(\d{2}):(\d{2})$/.exec(value)
  if (!match) return false
  return Number(match[1]) <= 23 && Number(match[2]) <= 59
}

function errorMessage(error: unknown): string {
  if (error instanceof ApiError) return error.message
  if (error instanceof Error && error.message) return error.message
  return String(error)
}

async function loadReplay(): Promise<void> {
  if (isReplay.value) {
    aiLoading.value = true
    try {
      const value = await apiGet<AiConfig>('/api/local/ai/config')
      if (disposed) return
      aiExisting.value = value
      const draft = aiDraftFromConfig(value)
      aiForm.baseUrl = draft.baseUrl
      aiForm.model = draft.model
      aiForm.secret = ''
      aiLoaded.value = true
    } catch (error) {
      if (disposed) return
      errorText.value = `读取现有 AI 配置失败：${errorMessage(error)}`
    } finally {
      if (!disposed) aiLoading.value = false
    }
  } else {
    aiLoaded.value = true
    aiLoading.value = false
  }

  // Availability is independent of the profile; check it on first run too so
  // an unavailable host can be skipped before the teacher form.
  webdavLoading.value = true
  webdavConfigStatus.value = 'loading'
  webdavConfigError.value = ''
  try {
    const result = await host.getWebdavConfig()
    if (disposed) return
    webdavAvailable.value = result.available
    webdavExisting.value = result.config
    webdavConfigStatus.value = result.available ? 'ready' : 'unavailable'
    if (isReplay.value && result.config.configured) {
      webdavChoice.value = 'keep'
      webdavDraft.url = result.config.url || ''
      webdavDraft.username = result.config.username || ''
    }
  } catch (error) {
    if (disposed) return
    webdavAvailable.value = false
    webdavConfigStatus.value = 'error'
    webdavConfigError.value = `读取 WebDAV 配置失败：${errorMessage(error)}`
  } finally {
    if (!disposed) webdavLoading.value = false
  }
}

async function loadNextcloudConfig(): Promise<void> {
  // A fresh deselected setup has no Nextcloud target: skip the probe entirely
  // instead of showing a configuration/status hint for a missing component.
  if (!nextcloudAvailable.value) {
    nextcloudExisting.value = null
    nextcloudConfigStatus.value = 'unavailable'
    nextcloudConfigError.value = ''
    return
  }
  nextcloudConfigStatus.value = 'loading'
  nextcloudConfigError.value = ''
  try {
    const result = await nextcloudHost.getNextcloudConfig()
    if (disposed) return
    nextcloudExisting.value = result.config
    nextcloudConfigStatus.value = result.available ? 'ready' : 'unavailable'
  } catch (error) {
    if (disposed) return
    nextcloudConfigStatus.value = 'error'
    nextcloudConfigError.value = `读取 Nextcloud 配置失败：${errorMessage(error)}`
  }
}

function nextFromAi(): void {
  errorText.value = ''
  aiSkipped.value = false
  if (!aiReady.value) {
    errorText.value = aiNeedsSecret.value && !aiSkipped.value
      ? '请填写 AI API 地址、模型和 API Key'
      : '请填写 AI API 地址和模型'
    return
  }
  step.value = 'webdav'
}

function skipAi(): void {
  aiSkipped.value = true
  aiForm.secret = ''
  errorText.value = ''
  step.value = 'webdav'
}

function chooseWebdav(value: string | number | boolean): void {
  if (value === 'unset' || value === 'yes' || value === 'no' || value === 'keep') {
    webdavChoice.value = value
    errorText.value = ''
    if (value === 'yes' && webdavExisting.value?.configured) {
      webdavDraft.url = webdavExisting.value.url || webdavDraft.url
      webdavDraft.username = webdavExisting.value.username || webdavDraft.username
    }
  }
}

function buildResult(): SetupServicesResult {
  const local: LocalSetupResult | null =
    autoSaveTouched.value || localBackupWillSave.value
      ? {
          autoSaveMinutes: autoSaveTouched.value
            ? autoSaveMinutes.value
            : undefined,
          backup: localBackupWillSave.value
            ? {
                enabled: localBackup.enabled,
                localTime: localBackup.localTime,
                intervalHours: localBackup.intervalHours,
                folderId: localBackup.folderId || undefined,
                folderDisplay: localBackup.folderDisplay || undefined,
                encrypted: localBackup.encrypted,
                password: localBackup.password || undefined,
                plaintextAcknowledged: localBackup.plaintextAcknowledged,
              }
            : null,
        }
      : null
  return {
    ai: aiSkipped.value
      ? null
      : {
          draft: { ...aiForm },
          expectedVersion: aiExisting.value?.ai_config_version ?? 0,
        },
    webdav: webdavWillWrite.value
      ? { draft: { ...webdavDraft, enabled: true } }
      : null,
    local,
  }
}

function clearLocalSecrets(): void {
  aiForm.secret = ''
  webdavDraft.password = ''
  localBackup.password = ''
}

function finish(): void {
  errorText.value = ''
  if (!aiSkipped.value && !aiReady.value) {
    errorText.value = 'AI 配置尚未完整：请返回上一步填写地址、模型和 API Key'
    step.value = 'ai'
    return
  }
  if (!webdavReady.value) {
    errorText.value = '请填写完整的 WebDAV 地址、用户名和密码，或选择暂不配置'
    return
  }
  if (localBackupWillSave.value && localBackup.enabled) {
    if (!localBackup.folderId && !localBackup.folderDisplay) {
      errorText.value = '请选择本地自动备份文件夹，或关闭自动备份'
      return
    }
    if (!validLocalTime(localBackup.localTime)) {
      errorText.value = '请填写自动备份的本地时间（HH:MM）'
      return
    }
    if (
      !Number.isInteger(localBackup.intervalHours)
      || localBackup.intervalHours < 1
    ) {
      errorText.value = '自动备份间隔必须是正整数小时'
      return
    }
    if (localBackup.encrypted && localBackupNeedsPassword.value && !localBackup.password) {
      errorText.value = '首次启用加密自动备份需要输入密码；密码丢失后无法恢复'
      return
    }
    if (!localBackup.encrypted && !localBackup.plaintextAcknowledged) {
      errorText.value = '请确认明文自动备份包含可读业务和照片'
      return
    }
  }
  const result = buildResult()
  if (!isReplay.value) {
    emit('collected', result)
    clearLocalSecrets()
    return
  }
  void applyReplay(result)
}

function rejectFrozen(): boolean {
  if (!props.frozen) return false
  errorText.value = '当前设置正在提交：请等待结果'
  return true
}

async function applyReplay(result: SetupServicesResult): Promise<void> {
  if (applying.value || rejectFrozen()) return
  applying.value = true
  errorText.value = ''
  try {
    if (result.ai && aiChanged.value) {
      const signature = JSON.stringify([
        result.ai.draft.baseUrl,
        result.ai.draft.model,
        result.ai.draft.secret,
        result.ai.expectedVersion,
      ])
      if (signature !== aiRequestSignature) {
        aiRequestId = crypto.randomUUID()
        aiRequestSignature = signature
      }
      const saved = await applyAiSetup(
        result.ai.draft,
        result.ai.expectedVersion,
        aiRequestId,
      )
      if (disposed) return
      if (!saved.configured || !saved.has_secret) {
        throw new Error('AI 配置已提交，但本机带密钥的配置未就绪')
      }
      aiExisting.value = saved
      aiForm.secret = ''
      if (!saved.ready) {
        ElMessage.warning('AI 配置已保存，但本机凭据当前不可用；可在设置中重新填写')
      }
    }
    if (result.webdav) {
      const saved = await applyWebdavSetup(host, result.webdav.draft)
      if (disposed) return
      if (saved) {
        webdavExisting.value = saved
        webdavChoice.value = 'keep'
      }
    }
    if (result.local) {
      if (
        result.local.autoSaveMinutes !== undefined
        && result.local.autoSaveMinutes !== replayAutoSaveApplied
      ) {
        await applyAutoSaveSetup(result.local, props.profileId)
        if (disposed) return
        replayAutoSaveApplied = result.local.autoSaveMinutes
      }
      if (result.local.backup) {
        const signature = JSON.stringify(result.local.backup)
        if (signature !== replayBackupAppliedSignature) {
          await applyBackupSetup(result.local.backup)
          if (disposed) return
          replayBackupAppliedSignature = signature
        }
      }
    }
    clearLocalSecrets()
    emit('finished')
  } catch (error) {
    errorText.value = `设置未完整保存：${errorMessage(error)}。可重试，已保存的配置不会被清除。`
  } finally {
    applying.value = false
  }
}

onMounted(() => {
  void loadReplay()
  void loadNextcloudConfig()
  void loadReplayAutoSave()
  void loadLocalBackup()
})

onBeforeUnmount(() => {
  disposed = true
  clearLocalSecrets()
})
</script>

<template>
  <div class="setup-services" data-d1="setup-services">
    <el-alert
      v-if="errorText"
      type="error"
      :closable="false"
      :title="errorText"
      data-d1="setup-services-error"
    />

    <template v-if="step === 'ai'">
      <p class="muted" data-d1="setup-ai-intro">
        填写你正在使用的 AI 服务地址、模型和 API Key。默认值是常用 DeepSeek
        官方配置，可直接修改；保存不会发起模型调用或产生费用。
      </p>
      <el-alert
        v-if="isReplay && existingAiText"
        type="info"
        :closable="false"
        data-d1="setup-ai-existing"
        :title="existingAiText"
      />
      <el-alert
        v-if="!aiLoaded && aiLoading"
        type="info"
        :closable="false"
        title="正在读取现有 AI 配置…"
      />
      <el-form label-width="112px" class="setup-services-form" @submit.prevent>
        <el-form-item label="API 地址" required>
          <el-input
            v-model="aiForm.baseUrl"
            maxlength="2048"
            :disabled="props.frozen || aiLoading"
            placeholder="例如 https://api.deepseek.com 或供应商 API 前缀"
            data-d1="setup-ai-base-url"
          />
          <p class="muted field-hint">
            填写供应商提供的 API 地址前缀，也可使用其他兼容服务。
          </p>
        </el-form-item>
        <el-form-item label="模型标识" required>
          <el-input
            v-model="aiForm.model"
            maxlength="200"
            :disabled="props.frozen || aiLoading"
            placeholder="例如 deepseek-flash"
            data-d1="setup-ai-model"
          />
          <p class="muted field-hint">按供应商实际提供的模型标识填写，可修改。</p>
        </el-form-item>
        <el-form-item label="API Key" :required="aiNeedsSecret">
          <el-input
            v-model="aiForm.secret"
            type="password"
            show-password
            maxlength="8192"
            :disabled="props.frozen || aiLoading"
            autocomplete="new-password"
            :placeholder="aiNeedsSecret ? '粘贴 API Key；仅暂存在本次启动内存' : '留空保持已保存密钥不变'"
            data-d1="setup-ai-secret"
          />
          <p class="muted field-hint">只用于本机 AI 配置，档案建立后由本机保护。</p>
        </el-form-item>
      </el-form>
      <div class="setup-services-actions">
        <el-button
          type="primary"
          :disabled="props.frozen || aiLoading"
          data-d1="setup-ai-next"
          @click="nextFromAi"
        >
          继续设置备份
        </el-button>
        <el-button
          text
          :disabled="props.frozen"
          data-d1="setup-ai-skip"
          @click="skipAi"
        >
          稍后设置 AI
        </el-button>
      </div>
    </template>

    <template v-else>
      <p class="muted" data-d1="setup-webdav-intro">
        是否现在配置 WebDAV 备份？只保存连接设置，不会自动上传。
      </p>
      <div class="webdav-guidance" data-d1="setup-webdav-guidance">
        <p>
          推荐使用
          <a
            href="https://data.cstcloud.cn/"
            target="_blank"
            rel="noopener noreferrer"
            data-d1="setup-webdav-recommendation"
          >中国科技云「数据胶囊」</a>。
          请在服务提供的数据空间中复制 WebDAV 地址、账号和专用密码，
          填入下方；也可使用其他兼容 WebDAV 服务。
        </p>
        <p class="muted">密码保存后由本机保护。</p>
      </div>
      <el-alert
        v-if="webdavLoading"
        type="info"
        :closable="false"
        data-d1="setup-webdav-loading"
        title="正在检查本机 WebDAV 配置…"
      />
      <el-alert
        v-else-if="!webdavAvailable"
        type="warning"
        :closable="false"
        data-d1="setup-webdav-unavailable"
        title="本机当前未启用 WebDAV 配置；可以先跳过，之后在设置中重试。"
      />
      <el-alert
        v-if="webdavExisting?.configured"
        type="info"
        :closable="false"
        data-d1="setup-webdav-existing"
        title="现有 WebDAV 配置会保留；只有填写新地址并明确更新时才会替换。"
      />
      <el-radio-group
        :model-value="webdavChoice"
        :disabled="props.frozen"
        class="webdav-choice"
        data-d1="setup-webdav-choice"
        @change="chooseWebdav"
      >
        <el-radio v-if="webdavExisting?.configured" value="keep">
          保留现有 WebDAV 配置
        </el-radio>
        <el-radio v-if="webdavAvailable && !webdavLoading" value="yes">
          {{ webdavExisting?.configured ? '更新 WebDAV 设置' : '配置 WebDAV 备份' }}
        </el-radio>
        <el-radio value="no">{{ webdavChoiceNoLabel }}</el-radio>
      </el-radio-group>
      <el-form
        v-if="webdavChoice === 'yes'"
        label-width="112px"
        class="setup-services-form"
        @submit.prevent
      >
        <el-form-item label="服务器地址" required>
          <el-input
            v-model="webdavDraft.url"
            maxlength="2048"
            placeholder="粘贴服务提供的 WebDAV 地址"
            data-d1="setup-webdav-url"
          />
          <p class="muted field-hint">填写服务提供的 WebDAV 地址。</p>
        </el-form-item>
        <el-form-item label="用户名" required>
          <el-input
            v-model="webdavDraft.username"
            maxlength="200"
            autocomplete="username"
            data-d1="setup-webdav-username"
          />
        </el-form-item>
        <el-form-item label="专用密码" :required="webdavNeedsPassword">
          <el-input
            v-model="webdavDraft.password"
            type="password"
            show-password
            maxlength="8192"
            autocomplete="new-password"
            :placeholder="webdavNeedsPassword ? '粘贴服务提供的 WebDAV 密码' : '留空保持已保存密码不变'"
            data-d1="setup-webdav-password"
          />
        </el-form-item>
      </el-form>

      <section class="local-setup" data-d1="setup-local-settings">
        <h4>本地自动保存与备份</h4>
        <p v-if="isReplay" class="muted" data-d1="setup-local-replay-note">
          下面是当前自动保存与自动备份设置。只有明确改动才会保存；不会覆盖已有云计划、
          自定义间隔或你已关闭的计划。
        </p>
        <p v-else class="muted">
          自动保存只写本机档案，可随时在设置中修改。
          <template v-if="nextcloudAvailable">
            未配置 WebDAV 或 Nextcloud 时，
          </template>
          <template v-else>
            未配置 WebDAV 时，
          </template>
          也可把完整和增量备份保存到本地文件夹；开启后第一次创建完整基线，以后按计划增量，
          错过的时段下次只补一次。
        </p>
        <el-form label-width="112px" class="setup-services-form" @submit.prevent>
          <el-form-item label="自动保存">
            <el-alert
              v-if="autoSaveError"
              type="error"
              :closable="false"
              :title="autoSaveError"
              data-d1="setup-auto-save-error"
            />
            <p v-if="autoSaveLoading" class="muted field-hint" data-d1="setup-auto-save-loading">
              正在读取现有自动保存设置…
            </p>
            <el-select
              v-model="autoSaveMinutes"
              :disabled="
                props.frozen
                || applying
                || (isReplay && (!autoSaveLoaded || autoSaveLoading))
              "
              data-d1="setup-auto-save"
              @change="markAutoSave"
            >
              <el-option
                v-for="minutes in AUTO_SAVE_OPTIONS"
                :key="minutes"
                :label="minutes === 0 ? '关闭自动保存' : `每 ${minutes} 分钟`"
                :value="minutes"
              />
            </el-select>
            <p class="muted field-hint">只影响本机编辑页；关闭后仍可手动保存。</p>
          </el-form-item>
        </el-form>

        <div class="cloud-backup-status" data-d1="setup-cloud-backup-status">
          <el-alert
            v-if="webdavConfigStatus === 'error'"
            type="error"
            :closable="false"
            :title="webdavConfigError"
            data-d1="setup-webdav-config-error"
          />
          <el-alert
            v-if="nextcloudConfigStatus === 'error'"
            type="error"
            :closable="false"
            :title="nextcloudConfigError"
            data-d1="setup-nextcloud-config-error"
          />
          <el-alert
            v-if="webdavConfigStatus === 'unavailable'"
            type="info"
            :closable="false"
            data-d1="setup-webdav-config-unavailable"
            title="未读取到 WebDAV 账户状态：可能尚未配置或本机未启用，不会据此建议新建本地计划。"
          />
          <el-alert
            v-if="nextcloudAvailable && nextcloudConfigStatus === 'unavailable'"
            type="info"
            :closable="false"
            data-d1="setup-nextcloud-config-unavailable"
            title="未读取到 Nextcloud 账户状态：可能尚未配置或本机未启用，不会据此建议新建本地计划。"
          />
          <el-alert
            v-if="webdavCredentialsUnavailable"
            type="warning"
            :closable="false"
            :title="`WebDAV 已配置，但本机保存的凭据不可用：${webdavExisting?.detail || '请重新填写密码'}；不会当作未配置处理。`"
            data-d1="setup-webdav-credentials-unavailable"
          />
          <el-alert
            v-if="nextcloudCredentialsUnavailable"
            type="warning"
            :closable="false"
            :title="`Nextcloud 已配置，但本机保存的凭据不可用：${nextcloudExisting?.detail || '请重新填写密码'}；不会当作未配置处理。`"
            data-d1="setup-nextcloud-credentials-unavailable"
          />
          <el-alert
            v-if="noCloudBackupTargets"
            type="info"
            :closable="false"
            data-d1="setup-local-no-cloud-recommendation"
            :title="nextcloudAvailable
              ? '尚未配置 WebDAV 或 Nextcloud，建议开启本地自动保存和每小时增量备份'
              : '尚未配置 WebDAV，建议开启本地自动保存和每小时增量备份'"
          />
          <el-alert
            v-else-if="cloudTargetLabels.length && !localBackupManagedElsewhere"
            type="info"
            :closable="false"
            data-d1="setup-cloud-targets"
            :title="cloudTargetMessage"
          />
        </div>

        <el-alert
          v-if="localPlanError"
          type="error"
          :closable="false"
          :title="localPlanError"
          data-d1="setup-local-backup-read-error"
        />
        <el-alert
          v-else-if="localBackupLoading"
          type="info"
          :closable="false"
          title="正在检查本机自动备份计划…"
        />
        <template v-else>
          <el-alert
            v-if="localBackupManagedElsewhere"
            type="info"
            :closable="false"
            data-d1="setup-local-backup-managed-elsewhere"
            :title="`已启用 ${localBackupDestinationLabel} 自动备份（${localBackup.localTime}，每 ${localBackup.intervalHours} 小时，${localBackup.encrypted ? '密码加密' : '明文'}）；本页不会覆盖现有云计划。`"
          />
          <el-form
            v-if="!localBackupManagedElsewhere"
            label-width="112px"
            class="setup-services-form"
            @submit.prevent
          >
            <el-form-item label="本地自动备份">
              <el-switch
                :model-value="localBackup.enabled"
                :disabled="props.frozen || applying || localBackupLoading"
                data-d1="setup-backup-enabled"
                @change="onLocalBackupEnabled"
              />
              <p class="muted field-hint">
                {{ isReplay ? '只有明确开启或修改后才会保存。' : '默认关闭；开启后保存到下面选择的本地文件夹。' }}
              </p>
            </el-form-item>
            <template v-if="localBackup.enabled">
              <el-form-item label="备份文件夹" required>
                <p class="muted" data-d1="setup-backup-folder">{{ localBackup.folderDisplay || '尚未选择' }}</p>
                <el-button
                  size="small"
                  :disabled="props.frozen || applying || localBackupLoading"
                  data-d1="setup-backup-choose-folder"
                  @click="chooseLocalBackupFolder"
                >
                  选择文件夹
                </el-button>
              </el-form-item>
              <el-form-item label="备份时间" required>
                <el-input
                  v-model="localBackup.localTime"
                  maxlength="5"
                  placeholder="02:00"
                  data-d1="setup-backup-time"
                  :disabled="props.frozen || applying"
                  @input="markLocalBackup"
                />
                <p class="muted field-hint">本地时间（00:00–23:59）；应用打开时检查。</p>
              </el-form-item>
              <el-form-item label="备份间隔" required>
                <el-select
                  v-model="localBackup.intervalHours"
                  :disabled="props.frozen || applying"
                  data-d1="setup-backup-interval"
                  @change="markLocalBackup"
                >
                  <el-option
                    v-for="hours in LOCAL_BACKUP_INTERVAL_OPTIONS"
                    :key="hours"
                    :label="`每 ${hours} 小时`"
                    :value="hours"
                  />
                </el-select>
                <p class="muted field-hint">默认每 1 小时检查；首次完整，之后增量。</p>
              </el-form-item>
              <el-form-item label="加密方式" required>
                <el-radio-group
                  :model-value="localBackup.encrypted ? 'password' : 'plaintext'"
                  :disabled="props.frozen || applying"
                  data-d1="setup-backup-encryption"
                  @change="onLocalBackupEncryption"
                >
                  <el-radio value="password">密码加密</el-radio>
                  <el-radio value="plaintext">明文（含可读业务与照片）</el-radio>
                </el-radio-group>
              </el-form-item>
              <el-form-item v-if="localBackup.encrypted" label="备份密码" :required="localBackupNeedsPassword">
                <el-input
                  v-model="localBackup.password"
                  type="password"
                  show-password
                  autocomplete="new-password"
                  :placeholder="localBackupNeedsPassword ? '设置自动备份密码；丢失后无法恢复' : '留空沿用已保存密码'"
                  data-d1="setup-backup-password"
                  :disabled="props.frozen || applying"
                  @input="markLocalBackup"
                />
              </el-form-item>
              <el-form-item v-else label="明文确认">
                <el-checkbox
                  v-model="localBackup.plaintextAcknowledged"
                  data-d1="setup-backup-plaintext-ack"
                  :disabled="props.frozen || applying"
                  @change="markLocalBackup"
                >
                  我了解明文备份包含可读业务和照片
                </el-checkbox>
              </el-form-item>
            </template>
          </el-form>
          <el-alert
            v-if="localBackupError"
            type="error"
            :closable="false"
            :title="localBackupError"
            data-d1="setup-local-backup-error"
          />
        </template>
      </section>

      <div class="setup-services-actions">
        <el-button :disabled="props.frozen || applying" @click="step = 'ai'">上一步</el-button>
        <el-button
          type="primary"
          :loading="applying"
          :disabled="props.frozen || applying"
          data-d1="setup-webdav-finish"
          @click="finish"
        >
          {{ isReplay ? '应用设置' : '继续填写教师资料' }}
        </el-button>
      </div>
    </template>
  </div>
</template>

<style scoped>
.setup-services-form {
  margin-top: 14px;
}
.field-hint {
  margin: 4px 0 0;
  font-size: 0.78rem;
  line-height: 1.5;
}
.webdav-guidance {
  margin: 12px 0;
  padding: 12px;
  border: 1px solid var(--kgm-border);
  border-radius: 8px;
  background: var(--kgm-bg);
}
.webdav-guidance p {
  margin: 0 0 8px;
  line-height: 1.6;
}
.webdav-guidance p:last-child {
  margin-bottom: 0;
}
.local-setup {
  margin-top: 18px;
  padding-top: 14px;
  border-top: 1px solid var(--kgm-border);
}
.local-setup h4 {
  margin: 0 0 6px;
}
.webdav-choice {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
  margin: 10px 0;
}
.setup-services-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 12px;
  margin-top: 14px;
}
.setup-services-actions .el-button {
  margin-left: 0;
}
</style>
