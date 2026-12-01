/**
 * Background Nextcloud todo sync runner.
 *
 * The persisted interval is a UI preference; this runner only invokes the
 * existing status/sync API.  It does nothing while sync is disabled, while a
 * manual sync is in flight, or when the configured interval is zero.
 */

import type { TodoSyncStore } from './todoSync'

export interface TodoSyncRunnerOptions {
  store: TodoSyncStore
  intervalMinutes: () => number
  onSynced?: () => void | Promise<void>
  now?: () => number
  tickMs?: number
  setIntervalFn?: (handler: () => void, ms: number) => ReturnType<typeof setInterval>
  clearIntervalFn?: (handle: ReturnType<typeof setInterval>) => void
}

export interface TodoSyncRunner {
  start: () => void
  stop: () => void
  tick: () => Promise<void>
}

export function createTodoSyncRunner(options: TodoSyncRunnerOptions): TodoSyncRunner {
  const now = options.now ?? (() => Date.now())
  const tickMs = options.tickMs ?? 30_000
  const setTimer = options.setIntervalFn
    ?? ((handler, ms) => setInterval(handler, ms))
  const clearTimer = options.clearIntervalFn
    ?? ((handle) => clearInterval(handle))
  let timer: ReturnType<typeof setInterval> | null = null
  let lastAttemptAt: number | null = null
  let running = false

  async function tick(): Promise<void> {
    const minutes = options.intervalMinutes()
    if (minutes <= 0 || running) return
    try {
      if (!options.store.state.status) await options.store.loadStatus()
      if (!options.store.enabled.value || options.store.state.syncing) return
      const at = now()
      if (lastAttemptAt === null) {
        lastAttemptAt = at
        return
      }
      if (at - lastAttemptAt < minutes * 60_000) return
      running = true
      lastAttemptAt = at
      const ok = await options.store.syncNow()
      if (ok) await options.onSynced?.()
    } catch {
      // Status/sync failures stay visible in the todo-sync panel; the runner
      // never retries a fixed request or advances a last-success marker.
    } finally {
      running = false
    }
  }

  return {
    start(): void {
      if (timer !== null) return
      lastAttemptAt = now()
      timer = setTimer(() => {
        void tick()
      }, tickMs)
    },
    stop(): void {
      if (timer !== null) {
        clearTimer(timer)
        timer = null
      }
      lastAttemptAt = null
    },
    tick,
  }
}
