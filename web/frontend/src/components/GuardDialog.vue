<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { focusWithoutScroll } from '../ui/dom.ts'
import { lockScroll, unlockScroll } from '../ui/scrollLock.ts'
import BaseIcon from './BaseIcon.vue'

const props = withDefaults(
  defineProps<{
    open: boolean
    title: string
    message: string
    confirmLabel?: string
    cancelLabel?: string
    tone?: 'danger' | 'primary'
  }>(),
  { confirmLabel: '确认', cancelLabel: '取消', tone: 'danger' },
)

const emit = defineEmits<{ (e: 'confirm'): void; (e: 'cancel'): void }>()

let idCounter = 0
function nextId(): string {
  idCounter += 1
  return `guard-${idCounter}-${Math.floor(Math.random() * 1e6).toString(36)}`
}
const idSeed = nextId()
const titleId = `${idSeed}-title`
const descId = `${idSeed}-desc`

const cancelBtn = ref<HTMLButtonElement | null>(null)
let locked = false

function applyLock(open: boolean): void {
  if (open && !locked) {
    lockScroll()
    locked = true
  } else if (!open && locked) {
    unlockScroll()
    locked = false
  }
}

function cancel(): void {
  emit('cancel')
}

function confirm(): void {
  emit('confirm')
}

function onKeydown(event: KeyboardEvent): void {
  if (!props.open) return
  if (event.key === 'Escape') {
    event.preventDefault()
    cancel()
  }
}

watch(
  () => props.open,
  (open) => {
    applyLock(open)
    if (typeof window !== 'undefined') {
      if (open) window.addEventListener('keydown', onKeydown)
      else window.removeEventListener('keydown', onKeydown)
    }
    if (open) {
      void nextTick(() => focusWithoutScroll(cancelBtn.value))
    }
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  applyLock(false)
  if (typeof window !== 'undefined') window.removeEventListener('keydown', onKeydown)
})
</script>

<template>
  <Teleport to="body">
    <Transition name="guard-fade">
      <div v-if="open" class="modal-backdrop guard-backdrop" @click.self="cancel">
        <section
          class="guard-panel"
          role="alertdialog"
          aria-modal="true"
          :aria-labelledby="titleId"
          :aria-describedby="descId"
        >
          <div class="guard-icon" :class="tone" aria-hidden="true">
            <BaseIcon :name="tone === 'danger' ? 'alert' : 'info'" :size="23" />
          </div>
          <h2 :id="titleId" class="guard-title">{{ title }}</h2>
          <p :id="descId" class="guard-message">{{ message }}</p>
          <div class="guard-actions">
            <button ref="cancelBtn" type="button" class="btn btn-ghost" @click="cancel">{{ cancelLabel }}</button>
            <button type="button" class="btn" :class="tone === 'danger' ? 'btn-danger' : 'btn-pine'" @click="confirm">
              {{ confirmLabel }}
            </button>
          </div>
        </section>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
.guard-panel {
  width: min(430px, 100%);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 24px;
  box-shadow: var(--shadow-modal);
  padding: 26px 24px 22px;
  animation: panelIn 0.2s ease-out;
  text-align: center;
}

.guard-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 52px;
  height: 52px;
  border-radius: 50%;
  margin-bottom: 14px;
}

.guard-icon.danger {
  background: var(--danger-soft);
  color: var(--danger);
}

.guard-icon.primary {
  background: var(--emerald-soft);
  color: var(--emerald-strong);
}

.guard-title {
  font-size: 19px;
  font-weight: 800;
  color: var(--pine);
  line-height: 1.45;
}

.guard-message {
  margin-top: 8px;
  font-size: 14px;
  line-height: 1.75;
  color: var(--ink-soft);
  overflow-wrap: anywhere;
}

.guard-actions {
  display: flex;
  gap: 10px;
  margin-top: 22px;
}

.guard-actions .btn {
  flex: 1;
  min-height: 48px;
}

.guard-fade-enter-active,
.guard-fade-leave-active {
  transition: opacity 0.16s ease;
}

.guard-fade-enter-from,
.guard-fade-leave-to {
  opacity: 0;
}

@media (max-width: 720px) {
  .guard-backdrop {
    align-items: center;
    padding: 20px 16px;
  }

  .guard-panel {
    padding: 24px 18px 18px;
    border-radius: 22px;
  }

  .guard-actions {
    flex-direction: column-reverse;
  }
}
</style>
