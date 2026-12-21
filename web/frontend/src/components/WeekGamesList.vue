<script setup lang="ts">
import { GAME_KEYS, GAME_LABELS } from '../core/constants.ts'
import { gameDateLabel } from '../core/format.ts'
import type { GameKey, GamesPlan } from '../core/types.ts'
import BaseIcon from './BaseIcon.vue'

defineProps<{ games: GamesPlan }>()

const ICONS: Record<GameKey, string> = {
  collective_1: 'users',
  collective_2: 'sparkles',
  free_choice_1: 'dice',
  focus_area: 'compass',
}

const TONES: Record<GameKey, string> = {
  collective_1: 'emerald',
  collective_2: 'apricot',
  free_choice_1: 'pine',
  focus_area: 'sage',
}
</script>

<template>
  <div class="games-board" role="list" aria-label="四项游戏安排">
    <article
      v-for="key in GAME_KEYS"
      :key="key"
      class="game-card"
      :class="[{ 'is-empty': !games[key] || games[key]?.name.trim() === '' }, `tone-${TONES[key]}`]"
      role="listitem"
    >
      <div class="game-card-head">
        <span class="game-card-icon" aria-hidden="true">
          <BaseIcon :name="ICONS[key]" :size="17" />
        </span>
        <h3 class="game-card-label">{{ GAME_LABELS[key] }}</h3>
      </div>
      <template v-if="games[key] && games[key]?.name.trim() !== ''">
        <p class="game-card-name">{{ games[key]?.name }}</p>
        <p class="game-card-date">
          <BaseIcon name="calendar" :size="14" />
          <span>{{ gameDateLabel(games[key]?.date ?? null) }}</span>
        </p>
      </template>
      <template v-else-if="games[key]">
        <p class="game-card-name missing">待填写游戏名称</p>
        <p class="game-card-date">
          <BaseIcon name="calendar" :size="14" />
          <span>{{ gameDateLabel(games[key]?.date ?? null) }}</span>
        </p>
      </template>
      <p v-else class="game-card-empty">暂未安排</p>
    </article>
  </div>
</template>

<style scoped>
.games-board {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
}

.game-card {
  --game-tone: var(--emerald);
  --game-soft: var(--emerald-soft);
  display: flex;
  flex-direction: column;
  gap: 7px;
  min-width: 0;
  padding: 14px 14px 13px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 17px;
  box-shadow: var(--shadow-card);
}

.game-card.tone-apricot {
  --game-tone: var(--apricot-strong);
  --game-soft: var(--apricot-soft);
}

.game-card.tone-pine {
  --game-tone: var(--pine);
  --game-soft: #e8ece7;
}

.game-card.tone-sage {
  --game-tone: #4f7b68;
  --game-soft: #eaf2ed;
}

.game-card.is-empty {
  background: rgba(255, 253, 248, 0.72);
  box-shadow: none;
  border-style: dashed;
}

.game-card-head {
  display: flex;
  align-items: center;
  gap: 8px;
}

.game-card-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border-radius: 10px;
  background: var(--game-soft);
  color: var(--game-tone);
  flex: none;
}

.game-card-label {
  font-size: 12.5px;
  font-weight: 700;
  color: var(--ink-soft);
  line-height: 1.4;
}

.game-card-name {
  font-size: 15px;
  font-weight: 700;
  color: var(--ink);
  line-height: 1.55;
  overflow-wrap: anywhere;
  word-break: break-word;
}

.game-card-name.missing {
  color: var(--danger);
  font-weight: 600;
}

.game-card-date {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12.5px;
  color: var(--ink-muted);
  line-height: 1.5;
}

.game-card-empty {
  font-size: 13px;
  color: var(--ink-faint);
  line-height: 1.6;
  padding: 2px 0;
}

@media (max-width: 900px) {
  .games-board {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 10px;
  }

  .game-card {
    padding: 12px 12px 11px;
    border-radius: 15px;
  }

  .game-card-name {
    font-size: 14.5px;
  }
}

@media (max-width: 360px) {
  .games-board {
    grid-template-columns: 1fr;
  }
}
</style>
