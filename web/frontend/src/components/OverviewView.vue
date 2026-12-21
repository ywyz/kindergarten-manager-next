<script setup lang="ts">
import { computed } from 'vue'
import { weekRangeFromDays } from '../core/format.ts'
import type { Week, WeekContent } from '../core/types.ts'
import BaseIcon from './BaseIcon.vue'
import ConfirmationHistory from './ConfirmationHistory.vue'
import WeekDaysBoard from './WeekDaysBoard.vue'
import WeekGamesList from './WeekGamesList.vue'

const props = defineProps<{
  week: Week
  content: WeekContent
  dirty: boolean
}>()

defineEmits<{ (e: 'edit'): void; (e: 'view-snapshot', confirmationId: string): void }>()

const range = computed(() => weekRangeFromDays(props.content.days))
</script>

<template>
  <div class="overview-layout">
    <div class="overview-main">
      <div v-if="dirty" class="overview-draft-note" role="status">
        <span class="draft-note-dot" aria-hidden="true"></span>
        <p>当前整周内容包含你尚未保存的修改，保存后搭班老师刷新才能看到。</p>
        <button type="button" class="text-btn small" @click="$emit('edit')">
          <BaseIcon name="edit" :size="14" />
          <span>继续编辑</span>
        </button>
      </div>

      <section class="overview-section" aria-labelledby="overview-days-title">
        <header class="section-head">
          <div>
            <h2 id="overview-days-title" class="section-title">五日安排</h2>
            <p class="section-sub">周一至周五 · 晨谈与集体活动</p>
          </div>
          <span class="section-tag">
            <BaseIcon name="calendar" :size="14" />
            <span>{{ range }}</span>
          </span>
        </header>
        <WeekDaysBoard :content="content" />
      </section>

      <section class="overview-section" aria-labelledby="overview-games-title">
        <header class="section-head">
          <div>
            <h2 id="overview-games-title" class="section-title">本周游戏</h2>
            <p class="section-sub">四项游戏安排与日期</p>
          </div>
        </header>
        <WeekGamesList :games="content.games" />
      </section>

      <button type="button" class="btn btn-soft overview-edit-cta" @click="$emit('edit')">
        <BaseIcon name="edit" :size="17" />
        <span>进入编辑，调整共享周计划</span>
      </button>
    </div>

    <aside class="overview-aside" aria-label="确认记录">
      <ConfirmationHistory
        :confirmations="week.confirmations"
        :active-version="week.version"
        @view="(id) => $emit('view-snapshot', id)"
      />
    </aside>
  </div>
</template>

<style scoped>
.overview-layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 304px;
  gap: 24px;
  align-items: start;
}

.overview-main {
  display: flex;
  flex-direction: column;
  gap: 22px;
  min-width: 0;
}

.overview-aside {
  min-width: 0;
  position: sticky;
  top: 82px;
}

.overview-draft-note {
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 10px 12px 10px 14px;
  border-radius: 14px;
  background: var(--apricot-tint);
  border: 1px solid #f0d8c2;
  color: #6f3d1b;
  font-size: 13px;
  line-height: 1.55;
}

.overview-draft-note p {
  flex: 1;
  min-width: 0;
}

.draft-note-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--apricot);
  flex: none;
}

.section-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
}

.section-title {
  font-size: 18px;
  font-weight: 800;
  color: var(--pine);
  line-height: 1.4;
  letter-spacing: 0.01em;
}

.section-sub {
  margin-top: 2px;
  font-size: 12.5px;
  color: var(--ink-muted);
}

.section-tag {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 10px;
  border-radius: 999px;
  background: rgba(255, 253, 248, 0.8);
  border: 1px solid var(--line);
  font-size: 12px;
  font-weight: 600;
  color: var(--ink-soft);
  white-space: nowrap;
}

.overview-edit-cta {
  align-self: flex-start;
  min-height: 48px;
}

@media (max-width: 1179px) {
  .overview-layout {
    grid-template-columns: 1fr;
    gap: 22px;
  }

  .overview-aside {
    position: static;
  }
}

@media (max-width: 720px) {
  .overview-main {
    gap: 18px;
  }

  .overview-draft-note {
    flex-wrap: wrap;
    gap: 6px 8px;
    padding: 10px 12px;
  }

  .overview-draft-note p {
    flex-basis: calc(100% - 20px);
  }

  .overview-draft-note .text-btn {
    margin-left: 17px;
  }

  .section-head {
    align-items: center;
  }

  .section-title {
    font-size: 17px;
  }

  .section-tag {
    padding: 3px 8px;
    font-size: 11.5px;
  }

  .overview-edit-cta {
    align-self: stretch;
  }
}
</style>
