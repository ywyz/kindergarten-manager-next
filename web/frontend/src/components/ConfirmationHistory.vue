<script setup lang="ts">
import { ref, watch } from 'vue'
import { formatDateTime } from '../core/format.ts'
import { confirmantName } from '../core/constants.ts'
import type { ConfirmationSummary } from '../core/types.ts'
import BaseIcon from './BaseIcon.vue'

const props = withDefaults(
  defineProps<{
    confirmations: ConfirmationSummary[]
    activeVersion: number
    collapsible?: boolean
  }>(),
  { collapsible: false },
)

defineEmits<{ (e: 'view', confirmationId: string): void }>()

const expanded = ref(!props.collapsible)

watch(
  () => props.collapsible,
  (collapsible) => {
    expanded.value = !collapsible
  },
)
</script>

<template>
  <section class="card history-card" aria-labelledby="history-title">
    <header class="history-head">
      <div class="history-head-text">
        <h2 id="history-title" class="card-title">
          <BaseIcon name="lock" :size="17" />
          <span>确认记录</span>
          <span v-if="confirmations.length" class="history-count">{{ confirmations.length }}</span>
        </h2>
        <p class="card-sub">每次确认都会冻结一份只读快照；这里列出本次运行中已看到的记录，打开时仍会向服务核对权限。</p>
      </div>
      <button
        v-if="collapsible"
        type="button"
        class="history-toggle"
        :aria-expanded="expanded"
        @click="expanded = !expanded"
      >
        <span>{{ expanded ? '收起' : `查看 ${confirmations.length} 条` }}</span>
        <BaseIcon name="chevron-down" :size="16" :class="{ 'chev-open': expanded }" />
      </button>
    </header>

    <div v-show="!collapsible || expanded" class="history-body">
      <div v-if="confirmations.length === 0" class="history-empty">
        <span class="history-empty-icon" aria-hidden="true">
          <BaseIcon name="feather" :size="22" />
        </span>
        <p>还没有确认记录。核对整周内容并保存后，点击底部「确认本周」即可生成第一份只读快照。</p>
      </div>
      <ol v-else class="history-list">
        <li v-for="item in confirmations" :key="item.confirmation_id" class="history-item">
          <div class="history-item-main">
            <div class="history-item-top">
              <span class="history-seq">第 {{ item.confirmation_version }} 次确认</span>
              <span class="version-chip">草稿 v{{ item.version }}</span>
              <span v-if="item.version === activeVersion" class="current-chip">当前草稿版本</span>
            </div>
            <p class="history-meta">
              <span>{{ confirmantName(item.confirmed_by) }}</span>
              <span class="meta-sep" aria-hidden="true">·</span>
              <time :datetime="item.confirmed_at">{{ formatDateTime(item.confirmed_at) }}</time>
            </p>
          </div>
          <button
            type="button"
            class="btn btn-soft btn-sm history-view-btn"
            @click="$emit('view', item.confirmation_id)"
          >
            <BaseIcon name="eye" :size="15" />
            <span>查看快照</span>
          </button>
        </li>
      </ol>
    </div>
  </section>
</template>

<style scoped>
.history-card {
  padding: 18px 18px 16px;
  min-width: 0;
}

.history-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
}

.history-head-text {
  min-width: 0;
}

.history-count {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 21px;
  height: 21px;
  padding: 0 6px;
  border-radius: 999px;
  background: var(--emerald-soft);
  color: var(--emerald-deep);
  font-size: 11.5px;
  font-weight: 800;
  font-variant-numeric: tabular-nums;
}

.history-toggle {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  min-height: 36px;
  padding: 4px 8px;
  border-radius: 10px;
  font-size: 12.5px;
  font-weight: 700;
  color: var(--emerald-strong);
  white-space: nowrap;
  flex: none;
}

.history-toggle .base-icon {
  transition: transform 0.18s ease;
}

.history-toggle .chev-open {
  transform: rotate(180deg);
}

.history-body {
  margin-top: 14px;
}

.history-empty {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 14px;
  border-radius: 14px;
  border: 1px dashed var(--line-strong);
  background: var(--surface-input);
  color: var(--ink-muted);
  font-size: 13px;
  line-height: 1.7;
}

.history-empty-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 36px;
  height: 36px;
  border-radius: 12px;
  background: var(--emerald-tint);
  color: var(--emerald-strong);
  flex: none;
}

.history-list {
  display: flex;
  flex-direction: column;
  gap: 9px;
}

.history-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 11px 12px;
  border-radius: 14px;
  border: 1px solid var(--line);
  background: var(--surface-input);
}

.history-item-main {
  min-width: 0;
  flex: 1;
}

.history-item-top {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.history-seq {
  font-size: 13.5px;
  font-weight: 800;
  color: var(--pine);
}

.version-chip {
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--surface-tint);
  border: 1px solid var(--line);
  font-size: 11px;
  font-weight: 600;
  color: var(--ink-soft);
  font-variant-numeric: tabular-nums;
}

.current-chip {
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--emerald-soft);
  font-size: 11px;
  font-weight: 700;
  color: var(--emerald-deep);
}

.history-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 4px;
  font-size: 12px;
  color: var(--ink-muted);
  line-height: 1.5;
  font-variant-numeric: tabular-nums;
}

.meta-sep {
  opacity: 0.65;
}

.history-view-btn {
  flex: none;
  min-height: 38px;
  padding: 0 11px;
}

@media (max-width: 720px) {
  .history-card {
    padding: 15px 14px 14px;
  }

  .history-item {
    flex-direction: column;
    align-items: stretch;
    gap: 8px;
  }

  .history-view-btn {
    align-self: flex-end;
  }
}
</style>
