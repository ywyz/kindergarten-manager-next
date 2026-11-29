<script setup lang="ts">
/**
 * Page-level inline generation progress.
 *
 * This component is display-only and deliberately never renders provider
 * reasoning text. It is mounted as a fixed, non-modal stack in the lower-right
 * corner so a teacher can keep reading/editing the record while generation
 * runs. The owning page keeps the task state, polling and business guards.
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
  actions?: AiInlineAction[]
  dismissible?: boolean
}

const props = defineProps<{
  items: AiInlineItem[]
}>()

const HIDE_AFTER_MS = 10_000
const hiddenKeys = ref<Record<string, boolean>>({})
const hideTimers = new Map<string, ReturnType<typeof setTimeout>>()

function itemSignature(item: AiInlineItem): string {
  // elapsedSeconds intentionally excluded: a ticking clock is not progress.
  return JSON.stringify({
    key: item.key,
    title: item.title,
    phase: item.phase,
    status: item.status,
    summary: item.summary ?? '',
    detail: item.detail ?? '',
    attemptNo: item.attemptNo ?? null,
    actions: item.actions ?? [],
    dismissible: item.dismissible === true,
  })
}

function clearHideTimer(key: string): void {
  const timer = hideTimers.get(key)
  if (timer !== undefined) {
    clearTimeout(timer)
    hideTimers.delete(key)
  }
}

function startHideTimer(key: string): void {
  clearHideTimer(key)
  const timer = setTimeout(() => {
    hideTimers.delete(key)
    hiddenKeys.value = { ...hiddenKeys.value, [key]: true }
  }, HIDE_AFTER_MS)
  // Node-based component/source harnesses must not stay alive for 10s just
  // because a synthetic progress card was rendered.
  ;(timer as unknown as { unref?: () => void }).unref?.()
  hideTimers.set(key, timer)
}

const signatures = new Map<string, string>()

watch(
  () => props.items,
  (items) => {
    const present = new Set(items.map((item) => item.key))
    for (const key of [...hideTimers.keys()]) {
      if (!present.has(key)) clearHideTimer(key)
    }
    for (const key of [...signatures.keys()]) {
      if (!present.has(key)) signatures.delete(key)
    }
    const nextHidden = { ...hiddenKeys.value }
    for (const key of Object.keys(nextHidden)) {
      if (!present.has(key)) delete nextHidden[key]
    }
    for (const item of items) {
      const signature = itemSignature(item)
      if (signatures.get(item.key) === signature) continue
      signatures.set(item.key, signature)
      delete nextHidden[item.key]
      startHideTimer(item.key)
    }
    hiddenKeys.value = nextHidden
  },
  { deep: true, immediate: true },
)

const visibleItems = computed(() =>
  props.items.filter((item) => hiddenKeys.value[item.key] !== true),
)

onBeforeUnmount(() => {
  for (const timer of hideTimers.values()) clearTimeout(timer)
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
