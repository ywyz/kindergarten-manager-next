/**
 * Page-level automatic save runner.
 *
 * It only calls the editor's existing ``saveCurrent`` bridge.  It never
 * confirms a candidate, preview, version or publish step, and it stops while
 * the shell reports a blocking draft/busy write.  A failed/conflicted save
 * simply waits for the teacher's explicit resolution; the next window starts
 * a fresh interval.
 */

import type { LeaveEditor, SaveOutcome } from './leave'

export interface EditorAutoSaveOptions {
  bridge: () => LeaveEditor | null
  intervalMinutes: () => number
  blocked: () => boolean
  onOutcome?: (outcome: SaveOutcome) => void
  now?: () => number
  tickMs?: number
  setIntervalFn?: (handler: () => void, ms: number) => ReturnType<typeof setInterval>
  clearIntervalFn?: (handle: ReturnType<typeof setInterval>) => void
}

export interface EditorAutoSaveRunner {
  start: () => void
  stop: () => void
  tick: () => Promise<void>
  dirtySince: () => number | null
}

export function createEditorAutoSave(
  options: EditorAutoSaveOptions,
): EditorAutoSaveRunner {
  const now = options.now ?? (() => Date.now())
  const tickMs = options.tickMs ?? 15_000
  const setTimer = options.setIntervalFn
    ?? ((handler, ms) => setInterval(handler, ms))
  const clearTimer = options.clearIntervalFn
    ?? ((handle) => clearInterval(handle))
  let timer: ReturnType<typeof setInterval> | null = null
  let firstDirtyAt: number | null = null
  let dirtyIdentity: string | null = null
  let running = false

  async function tick(): Promise<void> {
    const minutes = options.intervalMinutes()
    const bridge = options.bridge()
    if (minutes <= 0 || !bridge) {
      firstDirtyAt = null
      return
    }
    if (options.blocked()) {
      firstDirtyAt = null
      dirtyIdentity = null
      return
    }
    if (!bridge.isDirty()) {
      firstDirtyAt = null
      dirtyIdentity = null
      return
    }
    const identity = bridge.identity()
    if (dirtyIdentity !== identity) {
      dirtyIdentity = identity
      firstDirtyAt = now()
      return
    }
    const at = now()
    if (firstDirtyAt === null) {
      firstDirtyAt = at
      return
    }
    if (at - firstDirtyAt < minutes * 60_000) return
    if (running) return
    running = true
    firstDirtyAt = null
    try {
      await bridge.settle?.()
      const current = options.bridge()
      if (!current || current.identity() !== identity || !current.isDirty()) return
      const outcome = await current.saveCurrent()
      options.onOutcome?.(outcome)
    } catch {
      // The editor's own state shows the failure; auto-save never retries or
      // changes the task/version on its own.
    } finally {
      running = false
    }
  }

  return {
    start(): void {
      if (timer !== null) return
      timer = setTimer(() => {
        void tick()
      }, tickMs)
    },
    stop(): void {
      if (timer !== null) {
        clearTimer(timer)
        timer = null
      }
      firstDirtyAt = null
      dirtyIdentity = null
    },
    tick,
    dirtySince: () => firstDirtyAt,
  }
}
