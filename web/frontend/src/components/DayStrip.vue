<script setup lang="ts">
import { ref } from 'vue'
import { formatShortDate, weekdayLabel } from '../core/calendar.ts'
import type { DayPlan } from '../core/types.ts'

const props = withDefaults(
  defineProps<{
    days: DayPlan[]
    baseDays: DayPlan[]
    active: number
    disabled?: boolean
  }>(),
  { disabled: false },
)

const emit = defineEmits<{ (e: 'select', index: number): void }>()

const tabRefs = ref<HTMLButtonElement[]>([])

function isChanged(index: number): boolean {
  const day = props.days[index]
  const base = props.baseDays[index]
  if (!day || !base) return false
  return day.morning_talk_topic !== base.morning_talk_topic || day.group_activity_theme !== base.group_activity_theme
}

function isFilled(index: number): boolean {
  const day = props.days[index]
  if (!day) return false
  return day.morning_talk_topic.trim() !== '' || day.group_activity_theme.trim() !== ''
}

function choose(index: number): void {
  if (props.disabled) return
  if (index < 0 || index >= props.days.length) return
  emit('select', index)
}

function move(index: number, step: number): void {
  if (props.disabled) return
  const count = props.days.length
  const next = (index + step + count) % count
  goTo(next)
}

function goTo(index: number): void {
  if (props.disabled) return
  if (index < 0 || index >= props.days.length) return
  emit('select', index)
  const button = tabRefs.value[index]
  if (button) button.focus()
}

function setTabRef(el: unknown, index: number): void {
  if (el instanceof HTMLButtonElement) tabRefs.value[index] = el
}
</script>

<template>
  <div class="day-strip" role="tablist" aria-label="选择要编辑的日期">
    <button
      v-for="(day, index) in days"
      :key="day.date"
      :ref="(el) => setTabRef(el, index)"
      type="button"
      role="tab"
      class="day-tab"
      :class="{ 'is-active': index === active, 'is-changed': isChanged(index), 'is-filled': isFilled(index) }"
      :aria-selected="index === active"
      aria-controls="day-editor-panel"
      :tabindex="index === active ? 0 : -1"
      :disabled="disabled"
      @click="choose(index)"
      @keydown.left.prevent="move(index, -1)"
      @keydown.right.prevent="move(index, 1)"
      @keydown.home.prevent="goTo(0)"
      @keydown.end.prevent="goTo(days.length - 1)"
    >
      <span class="day-tab-weekday">{{ weekdayLabel(day.date) }}</span>
      <span class="day-tab-date">{{ formatShortDate(day.date) }}</span>
      <span class="day-tab-dot" aria-hidden="true"></span>
      <span v-if="isChanged(index)" class="sr-only">已修改</span>
    </button>
  </div>
</template>

<style scoped>
.day-strip {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 8px;
}

.day-tab {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 2px;
  min-width: 0;
  min-height: 72px;
  padding: 8px 4px 7px;
  border-radius: 16px;
  border: 1px solid var(--line);
  background: var(--surface);
  color: var(--ink-soft);
  box-shadow: 0 1px 2px rgba(32, 59, 50, 0.03);
  transition: background-color 0.16s ease, border-color 0.16s ease, color 0.16s ease, transform 0.12s ease,
    box-shadow 0.16s ease;
  -webkit-tap-highlight-color: transparent;
}

.day-tab:hover:not(:disabled):not(.is-active) {
  border-color: var(--line-strong);
  background: var(--surface-pure);
}

.day-tab:active:not(:disabled) {
  transform: scale(0.98);
}

.day-tab:focus-visible {
  outline: none;
  border-color: var(--emerald);
  box-shadow: 0 0 0 3px rgba(28, 132, 106, 0.2);
}

.day-tab.is-active {
  background: linear-gradient(180deg, #1e8a70 0%, #16745d 100%);
  border-color: #16745d;
  color: #fffdf7;
  box-shadow: 0 12px 22px -14px rgba(22, 116, 93, 0.8);
}

.day-tab:disabled {
  opacity: 0.72;
}

.day-tab-weekday {
  font-size: 13.5px;
  font-weight: 700;
  line-height: 1.35;
  letter-spacing: 0.02em;
}

.day-tab-date {
  font-size: 12px;
  line-height: 1.35;
  color: var(--ink-muted);
  font-variant-numeric: tabular-nums;
}

.day-tab.is-active .day-tab-weekday {
  color: #fffdf7;
}

.day-tab.is-active .day-tab-date {
  color: rgba(255, 253, 247, 0.86);
}

.day-tab-dot {
  width: 5px;
  height: 5px;
  margin-top: 3px;
  border-radius: 50%;
  background: transparent;
}

.day-tab.is-filled .day-tab-dot {
  background: #8fc6b5;
}

.day-tab.is-changed .day-tab-dot {
  background: var(--apricot);
}

.day-tab.is-active.is-filled .day-tab-dot {
  background: rgba(255, 253, 247, 0.8);
}

.day-tab.is-active.is-changed .day-tab-dot {
  background: #ffd0a3;
}

@media (max-width: 390px) {
  .day-strip {
    gap: 6px;
  }

  .day-tab {
    min-height: 70px;
    border-radius: 15px;
  }
}
</style>
