<script setup lang="ts">
import { GAME_LABELS, WEEK_DAYS } from '../core/constants.ts'
import { gamesForDate } from '../core/content.ts'
import { formatMonthDay, gameEntrySummary } from '../core/format.ts'
import type { WeekContent } from '../core/types.ts'
import BaseIcon from './BaseIcon.vue'

defineProps<{ content: WeekContent }>()

function weekdayOf(index: number): string {
  return WEEK_DAYS[index]?.weekday ?? ''
}

function monthDayOf(index: number, date: string): string {
  return WEEK_DAYS[index]?.monthDay ?? formatMonthDay(date)
}

function dayGames(content: WeekContent, date: string) {
  return gamesForDate(content, date).map((item) => ({
    key: item.key,
    label: GAME_LABELS[item.key],
    summary: gameEntrySummary(item.entry),
  }))
}
</script>

<template>
  <div class="days-board" role="list" aria-label="周一至周五的安排">
    <article v-for="(day, index) in content.days" :key="day.date" class="day-card" role="listitem">
      <header class="day-card-head">
        <div class="day-head-main">
          <span class="day-weekday">{{ weekdayOf(index) }}</span>
          <span class="day-date">{{ monthDayOf(index, day.date) }}</span>
        </div>
        <span class="day-head-mark" aria-hidden="true">
          <BaseIcon :name="index % 2 === 0 ? 'sun' : 'leaf'" :size="15" />
        </span>
      </header>

      <section class="day-block">
        <h3 class="block-label">
          <BaseIcon name="sun" :size="15" />
          <span>晨谈话题</span>
        </h3>
        <p v-if="day.morning_talk_topic.trim() !== ''" class="block-text">{{ day.morning_talk_topic }}</p>
        <p v-else class="block-empty">暂未填写</p>
      </section>

      <section class="day-block">
        <h3 class="block-label">
          <BaseIcon name="leaf" :size="15" />
          <span>集体活动主题</span>
        </h3>
        <p v-if="day.group_activity_theme.trim() !== ''" class="block-text">{{ day.group_activity_theme }}</p>
        <p v-else class="block-empty">暂未填写</p>
      </section>

      <div v-if="dayGames(content, day.date).length > 0" class="day-games">
        <span v-for="game in dayGames(content, day.date)" :key="game.key" class="day-game-chip">
          <span class="day-game-tag">{{ game.label }}</span>
          <span class="day-game-name">{{ game.summary }}</span>
        </span>
      </div>
    </article>
  </div>
</template>

<style scoped>
.days-board {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 12px;
  align-items: stretch;
}

.day-card {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 11px;
  min-width: 0;
  padding: 15px 14px 15px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 18px;
  box-shadow: var(--shadow-card);
}

.day-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding-bottom: 10px;
  border-bottom: 1px dashed var(--line);
}

.day-head-main {
  display: flex;
  align-items: baseline;
  gap: 7px;
  flex-wrap: wrap;
  min-width: 0;
}

.day-weekday {
  font-size: 15px;
  font-weight: 800;
  color: var(--pine);
  letter-spacing: 0.02em;
}

.day-date {
  font-size: 12px;
  color: var(--ink-muted);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.day-head-mark {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  border-radius: 9px;
  background: var(--emerald-tint);
  color: var(--emerald-strong);
  flex: none;
}

.day-block {
  min-width: 0;
}

.block-label {
  display: flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  font-weight: 700;
  color: var(--ink-soft);
  line-height: 1.5;
}

.block-label .base-icon {
  color: var(--apricot-strong);
}

.day-block:nth-of-type(2) .block-label .base-icon {
  color: var(--emerald-strong);
}

.block-text {
  margin-top: 4px;
  font-size: 14px;
  line-height: 1.75;
  color: var(--ink);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: break-word;
}

.block-empty {
  margin-top: 4px;
  font-size: 13px;
  color: var(--ink-faint);
  line-height: 1.7;
}

.day-games {
  display: flex;
  flex-direction: column;
  gap: 5px;
  margin-top: auto;
  padding-top: 9px;
  border-top: 1px dashed var(--line);
}

.day-game-chip {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 4px 6px;
  padding: 5px 8px;
  border-radius: 9px;
  background: var(--emerald-tint);
  font-size: 12px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.day-game-tag {
  flex: none;
  font-weight: 700;
  color: var(--emerald-strong);
}

.day-game-name {
  color: var(--ink-soft);
  min-width: 0;
}

@media (max-width: 900px) {
  .days-board {
    grid-template-columns: 1fr;
    gap: 10px;
  }

  .day-card {
    padding: 13px 15px 14px;
    gap: 9px;
    border-radius: 16px;
  }

  .day-card-head {
    padding-bottom: 8px;
  }

  .day-weekday {
    font-size: 15px;
  }

  .day-date {
    font-size: 12.5px;
  }

  .day-games {
    flex-direction: row;
    flex-wrap: wrap;
    padding-top: 8px;
  }
}
</style>
