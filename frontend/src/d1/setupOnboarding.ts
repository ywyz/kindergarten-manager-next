/**
 * First-launch service setup (AI provider + optional WebDAV backup).
 *
 * The local AI config API is profile-bound: before `/initialize` commits the
 * teacher profile it answers LOCAL_PROFILE_REQUIRED.  The wizard therefore
 * keeps the API key and WebDAV password only in component memory while the
 * teacher fills the existing identity/term form, then applies them immediately
 * after the one real initialization.  No browser storage, log, URL or
 * telemetry receives either secret.
 */

import { apiPatch } from './client'
import { desktopPreferences } from './desktopPreferences'
import { isIndeterminate, queryAiReceipt } from './operations'
import type { AiConfig } from './types'
import {
  createBackupScheduleHost,
  createWebdavHost,
  type WebdavConfigView,
  type WebdavHostMethods,
} from './backupMaintenance'

export const DEFAULT_AI_BASE_URL = 'https://api.deepseek.com'
export const DEFAULT_AI_MODEL = 'deepseek-flash'

export interface AiSetupDraft {
  baseUrl: string
  model: string
  /** Empty in replay means keep the existing protected secret unchanged. */
  secret: string
}

export interface WebdavSetupDraft {
  enabled: boolean
  url: string
  username: string
  password: string
}

export const LOCAL_BACKUP_INTERVAL_OPTIONS = [1, 2, 4, 6, 12, 24, 72] as const
export const LOCAL_BACKUP_DEFAULT_INTERVAL_HOURS = 1

export interface LocalBackupSetupDraft {
  enabled: boolean
  localTime: string
  intervalHours: number
  folderId?: string
  folderDisplay?: string
  encrypted: boolean
  password?: string
  plaintextAcknowledged: boolean
}

export interface LocalSetupResult {
  /** Only present when the teacher explicitly changed autosave. */
  autoSaveMinutes?: number
  /** Only present when the teacher explicitly touched the backup controls. */
  backup: LocalBackupSetupDraft | null
}

export interface SetupServicesResult {
  ai: {
    draft: AiSetupDraft
    expectedVersion: number
  } | null
  webdav: {
    draft: WebdavSetupDraft
  } | null
  local?: LocalSetupResult | null
}

/** Build the exact redacted-draft shape both first-run and replay use. */
export function aiDraftFromConfig(
  config: AiConfig | null,
): AiSetupDraft {
  return {
    baseUrl: config?.base_url || DEFAULT_AI_BASE_URL,
    model: config?.model || DEFAULT_AI_MODEL,
    secret: '',
  }
}

export function webdavHost(): WebdavHostMethods {
  return createWebdavHost()
}

/** Compare provider origins; a model/path change on the same origin may keep
 * the protected key, while a different scheme/host/port requires a new one. */
export function baseUrlOrigin(value: string): string {
  try {
    return new URL(value).origin
  } catch {
    return value.trim()
  }
}

/**
 * Save the AI endpoint/key after a profile exists.  The request id is supplied
 * by the caller and retained across every retry; an indeterminate transport
 * result is resolved through the original receipt instead of sending a second
 * side effect under a new key.
 */
export async function applyAiSetup(
  draft: AiSetupDraft,
  expectedVersion: number,
  requestId: string,
): Promise<AiConfig> {
  const body: Record<string, unknown> = {
    request_id: requestId,
    expected_ai_config_version: expectedVersion,
    protocol_id: 'chat_completions_v1',
    base_url: draft.baseUrl,
    model: draft.model,
  }
  // An empty replay field means "keep the protected secret"; never send null
  // or an empty string, which the API correctly rejects.
  if (draft.secret !== '') body.secret = draft.secret
  try {
    return await apiPatch<AiConfig>('/api/local/ai/config', body)
  } catch (error) {
    if (isIndeterminate(error)) {
      const receipt = await queryAiReceipt(requestId)
      if (receipt.state === 'found' && receipt.result) {
        return receipt.result as unknown as AiConfig
      }
    }
    throw error
  }
}

/** Persist a WebDAV endpoint only after an explicit opt-in. */
export async function applyWebdavSetup(
  host: WebdavHostMethods,
  draft: WebdavSetupDraft,
): Promise<WebdavConfigView | null> {
  if (!draft.enabled) return null
  const result = await host.saveWebdavConfig({
    url: draft.url,
    username: draft.username,
    password: draft.password,
  })
  if (
    !result.ok
    || !result.config.configured
    || !result.config.passwordAvailable
  ) {
    throw new Error('WebDAV 配置未能确认保存')
  }
  return result.config
}

/**
 * Apply one explicitly changed autosave value.  Reading the current archive
 * preference first makes a retry a no-op instead of writing the same value
 * again (especially the legitimate "0 = disabled" choice).
 */
export async function applyAutoSaveSetup(
  local: LocalSetupResult | null | undefined,
  profileId?: string,
): Promise<void> {
  if (!local || local.autoSaveMinutes === undefined || !profileId) return
  await desktopPreferences.setProfile(profileId)
  if (
    desktopPreferences.ready.value
    && desktopPreferences.state.autoSaveMinutes === local.autoSaveMinutes
  ) {
    return
  }
  await desktopPreferences.update({ autoSaveMinutes: local.autoSaveMinutes })
  if (desktopPreferences.error.value) {
    throw new Error(`自动保存设置未保存：${desktopPreferences.error.value}`)
  }
}

/** Apply one explicitly touched automatic-backup plan. */
export async function applyBackupSetup(
  backup: LocalBackupSetupDraft | null | undefined,
): Promise<void> {
  if (!backup) return
  const host = createBackupScheduleHost()
  await host.setBackupSchedule({
    enabled: backup.enabled,
    destination: 'local',
    local_time: backup.localTime,
    interval_hours: backup.intervalHours,
    folder_id: backup.folderId || undefined,
    password:
      backup.encrypted && backup.password
        ? backup.password
        : undefined,
    explicit_plaintext: !backup.encrypted,
  })
}

/**
 * Apply the first-run local preferences after the one profile initialization.
 * Autosave is profile-bound SQLite state; the automatic backup schedule is a
 * host machine timer.  Callers use the two granular helpers above to avoid
 * rewriting an already-applied value when retrying a later failure.
 */
export async function applyLocalSetup(
  local: LocalSetupResult | null | undefined,
  profileId?: string,
): Promise<void> {
  if (!local) return
  await applyAutoSaveSetup(local, profileId)
  await applyBackupSetup(local.backup)
}

export function clearDraftSecrets(result: SetupServicesResult | null): void {
  if (!result) return
  if (result.ai) result.ai.draft.secret = ''
  if (result.webdav) result.webdav.draft.password = ''
  if (result.local?.backup) result.local.backup.password = ''
}
