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
  baseUrlOrigin,
  applyWebdavSetup,
  webdavHost,
  type AiSetupDraft,
  type SetupServicesResult,
  type WebdavSetupDraft,
} from '../setupOnboarding'
import type { WebdavConfigView } from '../backupMaintenance'

const props = withDefaults(defineProps<{
  mode?: 'first-run' | 'replay'
  frozen?: boolean
  /** First-run return to edit a failed draft without losing memory-only input. */
  initial?: SetupServicesResult | null
}>(), {
  mode: 'first-run',
  frozen: false,
  initial: null,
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
const webdavChoice = ref<'unset' | 'yes' | 'no' | 'keep'>(
  initialWebdav ? 'yes' : props.initial ? 'no' : 'unset',
)
const errorText = ref('')
const applying = ref(false)
watch(
  applying,
  (value) => emit('busy', value),
  { immediate: true },
)
let aiRequestId = ''
let aiRequestSignature = ''
let disposed = false

const isReplay = computed(() => props.mode === 'replay')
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
  try {
    const result = await host.getWebdavConfig()
    if (disposed) return
    webdavAvailable.value = result.available
    if (isReplay.value) {
      webdavExisting.value = result.config
      if (result.config.configured) {
        webdavChoice.value = 'keep'
        webdavDraft.url = result.config.url || ''
        webdavDraft.username = result.config.username || ''
      }
    }
  } catch (error) {
    if (disposed) return
    webdavAvailable.value = false
    errorText.value = `读取 WebDAV 配置失败：${errorMessage(error)}`
  } finally {
    if (!disposed) webdavLoading.value = false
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
  }
}

function clearLocalSecrets(): void {
  aiForm.secret = ''
  webdavDraft.password = ''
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
