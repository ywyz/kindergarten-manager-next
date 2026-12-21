<script setup lang="ts">
import { GAME_KEYS, GAME_LABELS } from '../core/constants.ts'
import { formatShortDate, gameEntrySummary, weekdayLabel } from '../core/format.ts'
import type { WeekContent } from '../core/types.ts'
import BaseIcon from './BaseIcon.vue'

defineProps<{
  content: WeekContent
  activeDay: number
  weekVersion: number
  dirty: boolean
}>()

defineEmits<{ (e: 'select-day', index: number): void; (e: 'view-all'): void }>()
</script>

<template>
  <section class="card preview-card" aria-labelledby="preview-title">
    <header class="preview-head">
      <div>
        <h2 id="preview-title" class="card-title">
          <BaseIcon name="calendar" :size="17" />
          <span>整周速览</span>
        </h2>
        <p class="preview-state" :class="{ dirty }">
          <span class="preview-state-dot" aria-hidden="true"></span>
          <span>{{ dirty ? '含未保存修改 · 草稿' : `已保存 v${weekVersion}，搭班老师刷新后可见` }}</span>
        </p>
      </div>
      <button type="button" class="text-btn small" @click="$emit('view-all')">
        <BaseIcon name="eye" :size="15" />
        <span>整周查看</span>
      </button>
    </header>

    <ul class="preview-days">
      <li v-for="(day, index) in content.days" :key="day.date">
        <button
          type="button"
          class="preview-day"
          :class="{ 'is-active': index === activeDay }"
          :aria-current="index === activeDay ? 'true' : undefined"
          @click="$emit('select-day', index)"
        >
          <span class="preview-day-head">
            <span class="preview-day-name">{{ weekdayLabel(day.date) }}</span>
            <span class="preview-day-date">{{ formatShortDate(day.date) }}</span>
          </span>
          <span class="preview-line">
            <em>晨谈</em>
            <span :class="{ empty: day.morning_talk_topic.trim() === '' }">{{ day.morning_talk_topic.trim() || '留空' }}</span>
          </span>
          <span class="preview-line">
            <em>活动</em>
            <span :class="{ empty: day.group_activity_theme.trim() === '' }">{{ day.group_activity_theme.trim() || '留空' }}</span>
          </span>
        </button>
      </li>
    </ul>

    <div class="preview-games">
      <p class="preview-games-title">游戏安排</p>
      <ul class="preview-game-list">
        <li v-for="key in GAME_KEYS" :key="key" class="preview-game-row">
          <span class="preview-game-label">{{ GAME_LABELS[key] }}</span>
          <span class="preview-game-value" :class="{ empty: !content.games[key] }">
            {{ gameEntrySummary(content.games[key]) }}
          </span>
        </li>
      </ul>
    </div>
  </section>
</template>

<style scoped>
.preview-card {
  padding: 18px 16px 16px;
  min-width: 0;
}

.preview-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
}

.preview-state {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 4px;
  font-size: 12px;
  color: var(--emerald-strong);
  line-height: 1.5;
}

.preview-state.dirty {
  color: var(--apricot-ink);
}

.preview-state-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
  flex: none;
}

.preview-days {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin-top: 12px;
}

.preview-day {
  display: flex;
  flex-direction: column;
  gap: 4px;
  width: 100%;
  padding: 9px 10px;
  border-radius: 12px;
  border: 1px solid transparent;
  text-align: left;
  transition: background-color 0.15s ease, border-color 0.15s ease;
}

.preview-day:hover {
  background: var(--surface-tint);
}

.preview-day.is-active {
  background: var(--emerald-tint);
  border-color: #cfe5dc;
}

.preview-day-head {
  display: flex;
  align-items: baseline;
  gap: 5px;
}

.preview-day-name {
  font-size: 12.5px;
  font-weight: 800;
  color: var(--pine);
}

.preview-day.is-active .preview-day-name {
  color: var(--emerald-deep);
}

.preview-day-date {
  font-size: 11px;
  color: var(--ink-muted);
  font-variant-numeric: tabular-nums;
}

.preview-line {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  font-size: 12px;
  line-height: 1.55;
  color: var(--ink-soft);
  min-width: 0;
}

.preview-line em {
  flex: none;
  font-style: normal;
  font-size: 10.5px;
  font-weight: 700;
  color: var(--ink-muted);
  background: rgba(232, 222, 203, 0.45);
  border-radius: 5px;
  padding: 1px 5px;
  margin-top: 1px;
}

.preview-line span {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  overflow-wrap: anywhere;
  min-width: 0;
}

.preview-line span.empty {
  color: var(--ink-faint);
}

.preview-games {
  margin-top: 12px;
  padding-top: 12px;
  border-top: 1px dashed var(--line);
}

.preview-games-title {
  font-size: 12px;
  font-weight: 700;
  color: var(--ink-muted);
  margin-bottom: 6px;
}

.preview-game-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.preview-game-row {
  display: flex;
  align-items: baseline;
  gap: 8px;
  font-size: 12px;
  line-height: 1.55;
}

.preview-game-label {
  flex: none;
  width: 64px;
  color: var(--ink-muted);
  font-weight: 600;
}

.preview-game-value {
  flex: 1;
  min-width: 0;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.preview-game-value.empty {
  color: var(--ink-faint);
}
</style>
