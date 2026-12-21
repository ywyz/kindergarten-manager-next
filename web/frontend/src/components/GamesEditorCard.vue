<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, reactive } from 'vue'
import { weekDaysFor } from '../core/calendar.ts'
import { GAME_KEYS, GAME_LABELS, LIMITS } from '../core/constants.ts'
import type { GameEntry, GameKey, GamesPlan } from '../core/types.ts'
import BaseIcon from './BaseIcon.vue'

const props = withDefaults(
  defineProps<{
    games: GamesPlan
    weekStart: string
    disabled?: boolean
    errors?: Partial<Record<GameKey, string>>
  }>(),
  { disabled: false, errors: () => ({}) },
)

const weekDays = computed(() => weekDaysFor(props.weekStart) ?? [])

const emit = defineEmits<{
  (e: 'name', key: GameKey, value: string): void
  (e: 'date', key: GameKey, value: string | null): void
  (e: 'clear', key: GameKey): void
  (e: 'restore', key: GameKey, entry: GameEntry): void
}>()

const undoEntries = reactive<Partial<Record<GameKey, GameEntry>>>({})
const undoTimers = new Map<GameKey, ReturnType<typeof setTimeout>>()
const nameInputs: Partial<Record<GameKey, HTMLInputElement>> = {}

function setInputRef(el: unknown, key: GameKey): void {
  if (el instanceof HTMLInputElement) nameInputs[key] = el
}

function hasVisibleEntry(key: GameKey): boolean {
  const entry = props.games[key]
  if (!entry) return false
  return entry.name.trim() !== '' || entry.date !== null
}

function setUndo(key: GameKey, entry: GameEntry): void {
  clearUndoTimer(key)
  undoEntries[key] = { name: entry.name, date: entry.date ?? null }
  const timer = setTimeout(() => {
    delete undoEntries[key]
    undoTimers.delete(key)
  }, 8000)
  undoTimers.set(key, timer)
}

function clearUndoTimer(key: GameKey): void {
  const timer = undoTimers.get(key)
  if (timer !== undefined) {
    clearTimeout(timer)
    undoTimers.delete(key)
  }
}

function dropUndo(key: GameKey): void {
  clearUndoTimer(key)
  delete undoEntries[key]
}

function onName(key: GameKey, event: Event): void {
  const target = event.target as HTMLInputElement | null
  dropUndo(key)
  emit('name', key, target ? target.value : '')
}

function onDate(key: GameKey, event: Event): void {
  const target = event.target as HTMLSelectElement | null
  const value = target ? target.value : ''
  dropUndo(key)
  emit('date', key, value === '' ? null : value)
  if (value !== '' && !props.games[key]?.name.trim()) {
    void nextTick(() => {
      const input = nameInputs[key]
      if (input && !props.disabled) input.focus()
    })
  }
}

function clearEntry(key: GameKey): void {
  if (props.disabled) return
  const entry = props.games[key]
  if (!entry) return
  if (entry.name.trim() !== '' || entry.date !== null) {
    setUndo(key, entry)
  }
  emit('clear', key)
}

function undoClear(key: GameKey): void {
  if (props.disabled) return
  const entry = undoEntries[key]
  if (!entry) return
  dropUndo(key)
  emit('restore', key, { name: entry.name, date: entry.date })
}

onBeforeUnmount(() => {
  for (const timer of undoTimers.values()) clearTimeout(timer)
  undoTimers.clear()
})
</script>

<template>
  <article class="card editor-card games-editor" aria-labelledby="games-editor-title">
    <header class="editor-head">
      <div class="editor-head-main">
        <span class="games-head-icon" aria-hidden="true"><BaseIcon name="dice" :size="20" /></span>
        <div class="editor-head-text">
          <h2 id="games-editor-title" class="editor-title">本周游戏</h2>
          <p class="editor-sub">填写游戏名称并选择日期；不需要的游戏可以清空</p>
        </div>
      </div>
      <span class="games-count">4 项</span>
    </header>

    <ul class="game-edit-list">
      <li
        v-for="(key, idx) in GAME_KEYS"
        :key="key"
        class="game-edit-item"
        :class="{ 'has-error': Boolean(errors[key]), 'is-empty': !games[key] }"
      >
        <div class="game-edit-head">
          <div class="game-edit-title">
            <span class="game-index" aria-hidden="true">{{ idx + 1 }}</span>
            <span class="game-label-strong">{{ GAME_LABELS[key] }}</span>
            <span v-if="undoEntries[key]" class="cleared-tag">已清空</span>
          </div>
          <div class="game-edit-actions">
            <button
              v-if="undoEntries[key]"
              type="button"
              class="text-btn small"
              :disabled="disabled"
              @click="undoClear(key)"
            >
              <BaseIcon name="undo" :size="14" />
              <span>撤销</span>
            </button>
            <button
              type="button"
              class="text-btn small danger"
              :disabled="disabled || !hasVisibleEntry(key)"
              @click="clearEntry(key)"
            >
              <BaseIcon name="eraser" :size="14" />
              <span>清空</span>
            </button>
          </div>
        </div>

        <div class="game-edit-fields">
          <div class="game-field game-field-name">
            <label class="sr-only" :for="`game-name-${key}`">{{ GAME_LABELS[key] }}名称</label>
            <input
              :id="`game-name-${key}`"
              :ref="(el) => setInputRef(el, key)"
              class="text-input"
              :class="{ 'has-error': Boolean(errors[key]) }"
              type="text"
              :value="games[key]?.name ?? ''"
              :maxlength="LIMITS.gameNameMax"
              :disabled="disabled"
              placeholder="输入游戏名称"
              autocomplete="off"
              :aria-invalid="Boolean(errors[key])"
              @input="onName(key, $event)"
            />
          </div>
          <div class="game-field game-field-date">
            <label class="sr-only" :for="`game-date-${key}`">{{ GAME_LABELS[key] }}日期</label>
            <div class="select-wrap">
              <BaseIcon name="calendar" :size="16" class="select-icon" />
              <select
                :id="`game-date-${key}`"
                class="select-input"
                :value="games[key]?.date ?? ''"
                :disabled="disabled"
                @change="onDate(key, $event)"
              >
                <option value="">日期未定</option>
                <option v-for="day in weekDays" :key="day.date" :value="day.date">{{ day.weekday }} · {{ day.monthDay }}</option>
              </select>
              <BaseIcon name="chevron-down" :size="16" class="select-chevron" />
            </div>
          </div>
        </div>
        <p v-if="errors[key]" class="field-error">
          <BaseIcon name="alert" :size="14" />
          <span>{{ errors[key] }}</span>
        </p>
      </li>
    </ul>
  </article>
</template>

<style scoped>
.games-editor {
  padding: 20px 22px 8px;
}

.editor-card {
  padding: 20px 22px 22px;
  min-width: 0;
}

.editor-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 6px;
}

.editor-head-main {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
}

.games-head-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 48px;
  height: 52px;
  border-radius: 15px;
  background: var(--apricot-soft);
  color: var(--apricot-ink);
  flex: none;
}

.editor-head-text {
  min-width: 0;
}

.editor-title {
  font-size: 17.5px;
  font-weight: 800;
  color: var(--pine);
  line-height: 1.4;
  letter-spacing: 0.01em;
}

.editor-sub {
  margin-top: 2px;
  font-size: 12.5px;
  color: var(--ink-muted);
  line-height: 1.55;
}

.games-count {
  flex: none;
  padding: 2px 9px;
  border-radius: 999px;
  background: var(--surface-tint);
  border: 1px solid var(--line);
  font-size: 11.5px;
  font-weight: 700;
  color: var(--ink-soft);
  margin-top: 4px;
}

.game-edit-list {
  display: flex;
  flex-direction: column;
}

.game-edit-item {
  padding: 15px 0 16px;
  border-top: 1px dashed var(--line);
}

.game-edit-item:first-child {
  border-top: none;
}

.game-edit-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 9px;
}

.game-edit-title {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.game-index {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 21px;
  height: 21px;
  border-radius: 7px;
  background: var(--emerald-soft);
  color: var(--emerald-deep);
  font-size: 11.5px;
  font-weight: 800;
  flex: none;
  font-variant-numeric: tabular-nums;
}

.game-label-strong {
  font-size: 14.5px;
  font-weight: 700;
  color: var(--ink);
}

.cleared-tag {
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--apricot-soft);
  color: var(--apricot-ink);
  font-size: 11px;
  font-weight: 700;
}

.game-edit-actions {
  display: flex;
  align-items: center;
  gap: 2px;
  flex: none;
}

.game-edit-fields {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 176px;
  gap: 10px;
  align-items: start;
}

.game-field {
  min-width: 0;
}

.game-edit-item.is-empty .text-input {
  background: var(--surface-input);
}

@media (max-width: 720px) {
  .editor-card,
  .games-editor {
    padding: 16px 15px 6px;
    border-radius: 18px;
  }

  .editor-head {
    margin-bottom: 4px;
  }

  .games-head-icon {
    width: 44px;
    height: 48px;
    border-radius: 13px;
  }

  .editor-title {
    font-size: 16.5px;
  }

  .game-edit-item {
    padding: 13px 0 14px;
  }

  .game-edit-fields {
    grid-template-columns: 1fr;
    gap: 8px;
  }

  .game-label-strong {
    font-size: 14px;
  }
}
</style>
