/**
 * Per-profile desktop UI preferences.
 *
 * Authoritative storage is the local SQLite archive through the bounded local
 * API (migration 0026), not browser localStorage: pywebview may use a random
 * localhost port and a private browser profile on every launch, and archive
 * backup/restore must carry the choices to a new data root.  This module only
 * keeps an in-memory mirror for immediate UI feedback.
 */

import { reactive, ref } from 'vue'
import { apiGet, apiPut } from './client.ts'

export type DailyShareChoice = 'unset' | 'enabled' | 'disabled'

export interface DesktopPreferences {
  /** 0 disables automatic saving. */
  autoSaveMinutes: number
  /** 0 disables the background Nextcloud todo sync runner. */
  todoSyncMinutes: number
  /** The one automatic first-run/page guidance display for this profile. */
  firstRunGuideSeen: boolean
  dailyShareChoice: DailyShareChoice
  showCompletedTodos: boolean
}

export interface DesktopPreferencesApi {
  get(): Promise<DesktopPreferences>
  put(patch: Partial<DesktopPreferences>): Promise<DesktopPreferences>
}

export const AUTO_SAVE_OPTIONS = [0, 1, 5, 10, 15, 30] as const
export const TODO_SYNC_OPTIONS = [0, 5, 15, 30, 60] as const
export const PREFERENCE_ROOT = '/api/local/todos/desktop-preferences'

export const DEFAULT_PREFERENCES: DesktopPreferences = {
  autoSaveMinutes: 5,
  todoSyncMinutes: 15,
  firstRunGuideSeen: false,
  dailyShareChoice: 'unset',
  showCompletedTodos: false,
}

function allowedNumber(value: unknown, options: readonly number[], fallback: number): number {
  return typeof value === 'number' && options.includes(value) ? value : fallback
}

export function normalizePreferences(raw: unknown): DesktopPreferences {
  const value = raw && typeof raw === 'object' ? raw as Record<string, unknown> : {}
  const share = value.dailyShareChoice
  return {
    autoSaveMinutes: allowedNumber(
      value.autoSaveMinutes,
      AUTO_SAVE_OPTIONS,
      DEFAULT_PREFERENCES.autoSaveMinutes,
    ),
    todoSyncMinutes: allowedNumber(
      value.todoSyncMinutes,
      TODO_SYNC_OPTIONS,
      DEFAULT_PREFERENCES.todoSyncMinutes,
    ),
    firstRunGuideSeen: value.firstRunGuideSeen === true,
    dailyShareChoice:
      share === 'enabled' || share === 'disabled' || share === 'unset'
        ? share
        : 'unset',
    showCompletedTodos: value.showCompletedTodos === true,
  }
}

export function createDesktopPreferencesApi(): DesktopPreferencesApi {
  return {
    get: () => apiGet<DesktopPreferences>(PREFERENCE_ROOT),
    put: (patch) => apiPut<DesktopPreferences>(PREFERENCE_ROOT, patch),
  }
}

function patchOnly(
  patch: Partial<DesktopPreferences>,
  normalized: DesktopPreferences,
): Partial<DesktopPreferences> {
  const result: Partial<DesktopPreferences> = {}
  for (const key of Object.keys(patch) as Array<keyof DesktopPreferences>) {
    if (!(key in DEFAULT_PREFERENCES)) continue
    ;(result as Record<string, unknown>)[key] = normalized[key]
  }
  return result
}

export function createPreferencesStore(api: DesktopPreferencesApi) {
  const state = reactive<DesktopPreferences>({ ...DEFAULT_PREFERENCES })
  const ready = ref(false)
  const error = ref('')
  let loadedProfile = ''
  let loadSeq = 0
  let contextGeneration = 0
  let loadPromise: Promise<void> | null = null
  let writeQueue: Promise<void> = Promise.resolve()

  async function load(profileId = '', force = false): Promise<void> {
    if (!force && ready.value && profileId && loadedProfile === profileId) return
    const seq = ++loadSeq
    const promise = (async () => {
      try {
        const value = await api.get()
        if (seq !== loadSeq) return
        Object.assign(state, normalizePreferences(value))
        loadedProfile = profileId
        ready.value = true
        error.value = ''
      } catch (err) {
        if (seq !== loadSeq) return
        ready.value = false
        error.value = err instanceof Error ? err.message : '桌面偏好读取失败'
      }
    })()
    loadPromise = promise
    try {
      await promise
    } finally {
      if (loadPromise === promise) loadPromise = null
    }
  }

  async function setProfile(profileId: string): Promise<void> {
    if (profileId && profileId === loadedProfile && ready.value) return
    contextGeneration += 1
    loadSeq += 1
    loadedProfile = ''
    Object.assign(state, { ...DEFAULT_PREFERENCES })
    ready.value = false
    error.value = ''
    if (profileId) await load(profileId)
  }

  function clear(): void {
    contextGeneration += 1
    loadSeq += 1
    loadedProfile = ''
    Object.assign(state, { ...DEFAULT_PREFERENCES })
    ready.value = false
    error.value = ''
  }

  function update(patch: Partial<DesktopPreferences>): Promise<void> {
    const before: Partial<DesktopPreferences> = {}
    for (const key of Object.keys(patch) as Array<keyof DesktopPreferences>) {
      ;(before as Record<string, unknown>)[key] = state[key]
    }
    const normalized = normalizePreferences({ ...state, ...patch })
    const outgoing = patchOnly(patch, normalized)
    Object.assign(state, normalized)
    if (!Object.keys(outgoing).length) return writeQueue
    const generation = contextGeneration
    const current = writeQueue.then(async () => {
      try {
        if (generation !== contextGeneration) return
        if (!ready.value) {
          await (loadPromise ?? load(''))
        }
        if (!ready.value) throw new Error('桌面偏好尚未读取，暂未保存')
        if (generation !== contextGeneration) return
        // Reapply the teacher's choice after a late initial load.
        Object.assign(state, normalizePreferences({ ...state, ...outgoing }))
        if (generation !== contextGeneration) return
        const saved = await api.put(outgoing)
        if (generation !== contextGeneration) return
        Object.assign(state, normalizePreferences(saved))
        error.value = ''
      } catch (err) {
        if (generation !== contextGeneration) return
        Object.assign(state, normalizePreferences({ ...state, ...before }))
        error.value = err instanceof Error ? err.message : '桌面偏好保存失败'
      }
    })
    writeQueue = current
    return current
  }

  async function flush(): Promise<void> {
    await writeQueue
  }

  return { state, ready, error, load, setProfile, clear, update, flush }
}

export const desktopPreferences = createPreferencesStore(
  createDesktopPreferencesApi(),
)

export function autoSaveLabel(value: number): string {
  return value === 0 ? '关闭' : `每 ${value} 分钟`
}
