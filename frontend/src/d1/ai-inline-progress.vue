<script setup lang="ts">
/**
 * Page-level inline generation progress.
 *
 * This component is display-only. It is mounted as a fixed, non-modal stack in
 * the lower-right corner so a teacher can keep reading/editing the record while
 * generation runs. When a module supplies the provider's displayable
 * `progress.reasoning` snapshot, it is shown as escaped, bounded, scrollable
 * plain text for diagnosis; hidden chain-of-thought is never requested or
 * fabricated. The owning page keeps the task state, polling and business
 * guards.
 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import {
  progressRetryMessage,
  progressToneFor,
  type AiProgressTone,
} from './ai-progress'

export interface AiInlineAction {
  key: string
  label: string
  kind?: 'default' | 'primary' | 'danger'
  disabled?: boolean
}

export interface AiInlineItem {
  key: string
  title: string
  phase: string
  status: string
  summary?: string
  detail?: string
  elapsedSeconds?: number
  attemptNo?: number | null
  /**
   * A completed status may still wait for teacher review/adoption (for example
   * a weekly candidate whose auto-adopt is pending or blocked).  Such a card
   * never auto-hides until this becomes false or the item is removed.
   */
  completionPending?: boolean
  /** New operation identity with the same visible key; a change re-shows it. */
  runKey?: string
  actions?: AiInlineAction[]
  dismissible?: boolean
  /** Provider-returned displayable reasoning for the current snapshot. */
  reasoning?: string
  /** The provider text was cut off by the progress cache. */
  reasoningTruncated?: boolean
  /** No snapshot is retrievable (provider empty, read failed, or cache expired). */
  reasoningUnavailable?: boolean
}

const props = defineProps<{
  items: AiInlineItem[]
}>()

const HIDE_AFTER_MS = 10_000
const hiddenKeys = ref<Record<string, boolean>>({})
interface HideTimer {
  timer: ReturnType<typeof setTimeout>
  identity: string
}
const hideTimers = new Map<string, HideTimer>()
const lastStatuses = new Map<string, string>()
const lastIdentities = new Map<string, string>()

function clearHideTimer(key: string): void {
  const entry = hideTimers.get(key)
  if (entry !== undefined) {
    clearTimeout(entry.timer)
    hideTimers.delete(key)
  }
}

function startHideTimer(key: string, identity: string): void {
  clearHideTimer(key)
  const timer = setTimeout(() => {
    hideTimers.delete(key)
    hiddenKeys.value = { ...hiddenKeys.value, [key]: true }
  }, HIDE_AFTER_MS)
  // Node-based component/source harnesses must not stay alive for 10s just
  // because a synthetic progress card was rendered.
  ;(timer as unknown as { unref?: () => void }).unref?.()
  hideTimers.set(key, { timer, identity })
}

function isCompletedSuccess(item: AiInlineItem): boolean {
  return item.status === 'succeeded' && item.completionPending !== true
}

function attemptIdentity(item: AiInlineItem): string {
  return `${item.runKey ?? ''}|${item.attemptNo ?? ''}`
}

watch(
  () => props.items,
  (items) => {
    const present = new Set(items.map((item) => item.key))
    for (const key of [...hideTimers.keys()]) {
      if (!present.has(key)) clearHideTimer(key)
    }
    for (const key of [...lastStatuses.keys()]) {
      if (!present.has(key)) lastStatuses.delete(key)
    }
    for (const key of [...lastIdentities.keys()]) {
      if (!present.has(key)) lastIdentities.delete(key)
    }
    const nextHidden = { ...hiddenKeys.value }
    for (const key of Object.keys(nextHidden)) {
      if (!present.has(key)) delete nextHidden[key]
    }
    for (const item of items) {
      const previousStatus = lastStatuses.get(item.key)
      const previousIdentity = lastIdentities.get(item.key)
      const identity = attemptIdentity(item)
      if (!isCompletedSuccess(item)) {
        // Queued/thinking/waiting/retrying/reviewing/unknown/failed/paused
        // cards never disappear on their own.  A new live attempt also
        // restores a card that was already auto-hidden after an earlier
        // success.
        clearHideTimer(item.key)
        delete nextHidden[item.key]
        lastStatuses.set(item.key, item.status)
        lastIdentities.set(item.key, identity)
        continue
      }
      const timer = hideTimers.get(item.key)
      const alreadyHidden = nextHidden[item.key] === true
      const newAttempt = previousIdentity !== identity
      if (previousStatus !== 'succeeded' || newAttempt) {
        delete nextHidden[item.key]
        startHideTimer(item.key, identity)
      } else if (!timer && !alreadyHidden) {
        // First completed-success observation for this attempt, including a
        // waiting-to-adopt success that has just been marked complete.
        startHideTimer(item.key, identity)
      }
      // Repeated polling, elapsed ticks or summary updates within the same
      // completed attempt keep the existing timer and never restart it.
      lastStatuses.set(item.key, item.status)
      lastIdentities.set(item.key, identity)
    }
    hiddenKeys.value = nextHidden
  },
  { deep: true, immediate: true },
)

const visibleItems = computed(() =>
  props.items.filter((item) => hiddenKeys.value[item.key] !== true),
)

onBeforeUnmount(() => {
  for (const entry of hideTimers.values()) clearTimeout(entry.timer)
  hideTimers.clear()
})

/**
 * The real desktop WebView always has a body, so the fixed stack escapes a
 * hidden parent pane (for example the weekly AI tab). The in-memory test
 * document has no body; rendering in place keeps the same markup testable
 * without a browser-only target.
 */
const teleportEnabled =
  typeof document !== 'undefined' && Boolean(document.body)

const emit = defineEmits<{
  (e: 'action', itemKey: string, actionKey: string): void
  (e: 'dismiss', itemKey: string): void
  (e: 'close', itemKey: string): void
}>()

const teleportTarget =
  typeof document !== 'undefined' && document.body ? 'body' : null

function toneFor(item: AiInlineItem): AiProgressTone {
  return progressToneFor(item.status, item.phase)
}

function statusText(item: AiInlineItem): string {
  return progressRetryMessage(item.status, item.attemptNo ?? null, item.phase)
}

/**
 * Provider reasoning is diagnostic text only. A module passes a snapshot that
 * already matches the current task/execution/attempt; pending or retry states
 * suppress any leftover text so an earlier attempt cannot look current.
 */
// `dispatching` is the real in-flight streaming status on this backend, so a
// current snapshot must remain visible throughout it. Only states before an
// attempt produces provider data suppress leftovers.
const PRE_REASONING_STATUSES = new Set([
  'pending',
  'claimed',
  'retry_wait',
])

function hasReasoning(item: AiInlineItem): boolean {
  return (
    item.reasoning !== undefined ||
    item.reasoningTruncated !== undefined ||
    item.reasoningUnavailable !== undefined
  )
}

function reasoningIsPreAttempt(item: AiInlineItem): boolean {
  return PRE_REASONING_STATUSES.has(item.status)
}

function reasoningText(item: AiInlineItem): string {
  if (reasoningIsPreAttempt(item)) return '等待本次尝试返回思考过程…'
  if (typeof item.reasoning === 'string' && item.reasoning.trim() !== '') {
    return item.reasoning
  }
  if (item.reasoningUnavailable === true) {
    return '暂无可用思考过程：供应商未返回，或应用重启后内存缓存已过期。'
  }
  return '供应商尚未返回思考过程。'
}

function reasoningNote(item: AiInlineItem): string {
  if (item.reasoningTruncated === true && !reasoningIsPreAttempt(item)) {
    return '供应商思考过程过长，已截断，仅显示可用部分。'
  }
  return ''
}
</script>

<template>
  <Teleport :to="teleportTarget ?? 'body'" :disabled="!teleportTarget">
    <div
      v-if="visibleItems.length"
      class="ai-inline-stack"
      data-d1="ai-inline-progress"
      aria-live="polite"
    >
      <section
        v-for="item in visibleItems"
        :key="item.key"
        class="ai-inline-card"
        :class="`ai-inline-${toneFor(item)}`"
        :data-d1="`ai-inline-${item.key}`"
        :data-tone="toneFor(item)"
        :data-status="item.status"
      >
        <header class="ai-inline-head">
          <strong class="ai-inline-title" :data-d1="`ai-inline-title-${item.key}`">{{ item.title }}</strong>
          <button
            v-if="item.dismissible"
            type="button"
            class="ai-inline-close"
            :data-d1="`ai-inline-close-${item.key}`"
            aria-label="关闭此进度提示"
            @click="emit('close', item.key)"
          >
            ×
          </button>
        </header>
        <p class="ai-inline-phase" :data-d1="`ai-inline-phase-${item.key}`">
          {{ statusText(item) }}
          <span v-if="item.elapsedSeconds !== undefined" class="ai-inline-elapsed">
            已等待 {{ item.elapsedSeconds }} 秒
          </span>
        </p>
        <p v-if="item.detail" class="ai-inline-detail" :data-d1="`ai-inline-detail-${item.key}`">
          {{ item.detail }}
        </p>
        <p v-if="item.summary" class="ai-inline-summary" :data-d1="`ai-inline-summary-${item.key}`">
          {{ item.summary }}
        </p>
        <div
          v-if="hasReasoning(item)"
          class="ai-inline-reasoning"
          :data-d1="`ai-inline-reasoning-${item.key}`"
          :data-truncated="item.reasoningTruncated === true ? 'true' : undefined"
          :data-unavailable="item.reasoningUnavailable === true ? 'true' : undefined"
        >
          <p class="ai-inline-reasoning-label">供应商思考过程</p>
          <pre
            class="ai-inline-reasoning-text"
            tabindex="0"
            aria-label="供应商思考过程，可用方向键滚动"
            aria-live="off"
            :data-d1="`ai-inline-reasoning-text-${item.key}`"
          >{{ reasoningText(item) }}</pre>
          <p
            v-if="reasoningNote(item)"
            class="ai-inline-reasoning-note"
            :data-d1="`ai-inline-reasoning-note-${item.key}`"
          >{{ reasoningNote(item) }}</p>
        </div>
        <div v-if="item.actions?.length" class="ai-inline-actions">
          <button
            v-for="action in item.actions"
            :key="action.key"
            type="button"
            class="ai-inline-button"
            :class="`ai-inline-button-${action.kind ?? 'default'}`"
            :disabled="action.disabled"
            :data-d1="`ai-inline-action-${item.key}-${action.key}`"
            @click="emit('action', item.key, action.key)"
          >
            {{ action.label }}
          </button>
        </div>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.ai-inline-stack {
  position: fixed;
  right: 18px;
  bottom: 18px;
  z-index: 1800;
  display: flex;
  flex-direction: column;
  gap: 8px;
  width: min(360px, calc(100vw - 32px));
  max-height: min(70vh, 560px);
  overflow-y: auto;
  pointer-events: none;
}

.ai-inline-card {
  pointer-events: auto;
  padding: 10px 12px;
  border: 1px solid var(--kgm-border, #d0d5dd);
  border-left-width: 4px;
  border-radius: 8px;
  background: var(--kgm-surface, #fff);
  box-shadow: 0 8px 24px rgba(15, 23, 42, 0.18);
}

.ai-inline-active {
  border-left-color: var(--kgm-primary, #409eff);
}

.ai-inline-retry {
  border-left-color: var(--kgm-warning, #e6a23c);
  color: var(--kgm-warning, #b88230);
}

.ai-inline-success {
  border-left-color: var(--kgm-success, #67c23a);
}

.ai-inline-failed {
  border-left-color: var(--kgm-danger, #f56c6c);
  color: var(--kgm-danger, #c45656);
}

.ai-inline-unknown,
.ai-inline-paused,
.ai-inline-cancelled {
  border-left-color: var(--kgm-warning, #e6a23c);
}

.ai-inline-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
}

.ai-inline-title {
  font-size: 0.9rem;
  line-height: 1.3;
}

.ai-inline-close {
  flex: 0 0 auto;
  border: 0;
  background: transparent;
  color: var(--kgm-muted, #667085);
  font-size: 1rem;
  line-height: 1;
  cursor: pointer;
}

.ai-inline-phase,
.ai-inline-detail,
.ai-inline-summary {
  margin: 4px 0 0;
  font-size: 0.8rem;
  line-height: 1.45;
  color: var(--kgm-text, #344054);
}

.ai-inline-elapsed {
  margin-left: 6px;
  color: var(--kgm-muted, #667085);
  white-space: nowrap;
}

.ai-inline-detail {
  color: var(--kgm-muted, #667085);
}

/* The tone must survive the shared phase/summary text color, especially in
   narrow and dark themes where the hard-coded fallback would otherwise win. */
.ai-inline-retry .ai-inline-phase,
.ai-inline-retry .ai-inline-summary {
  color: var(--kgm-warning, #b88230);
  font-weight: 600;
}

.ai-inline-failed .ai-inline-phase,
.ai-inline-failed .ai-inline-summary {
  color: var(--kgm-danger, #c45656);
  font-weight: 600;
}

.ai-inline-unknown .ai-inline-phase,
.ai-inline-paused .ai-inline-phase {
  color: var(--kgm-warning, #b88230);
}

.ai-inline-summary {
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 7.5em;
  overflow: auto;
}

.ai-inline-reasoning {
  margin-top: 8px;
  padding: 6px 8px;
  border: 1px solid var(--kgm-border, #d0d5dd);
  border-radius: 6px;
  background: var(--kgm-surface-muted, rgba(15, 23, 42, 0.035));
}

.ai-inline-reasoning-label {
  margin: 0 0 3px;
  font-size: 0.76rem;
  font-weight: 600;
  color: var(--kgm-muted, #667085);
}

.ai-inline-reasoning-text {
  margin: 0;
  max-height: 9em;
  overflow: auto;
  font: inherit;
  font-size: 0.78rem;
  line-height: 1.45;
  color: var(--kgm-text, #344054);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: break-word;
}

.ai-inline-reasoning-text:focus-visible {
  outline: 2px solid var(--kgm-primary, #409eff);
  outline-offset: 1px;
}

.ai-inline-reasoning-note {
  margin: 4px 0 0;
  font-size: 0.75rem;
  color: var(--kgm-warning, #b88230);
}

.ai-inline-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}

.ai-inline-button {
  border: 1px solid var(--kgm-border, #d0d5dd);
  border-radius: 4px;
  padding: 3px 9px;
  background: var(--kgm-surface, #fff);
  color: var(--kgm-text, #344054);
  font-size: 0.8rem;
  cursor: pointer;
}

.ai-inline-button:disabled {
  cursor: not-allowed;
  opacity: 0.55;
}

.ai-inline-button-primary {
  border-color: var(--kgm-primary, #409eff);
  background: var(--kgm-primary, #409eff);
  color: #fff;
}

.ai-inline-button-danger {
  border-color: var(--kgm-danger, #f56c6c);
  color: var(--kgm-danger, #c45656);
}
</style>
