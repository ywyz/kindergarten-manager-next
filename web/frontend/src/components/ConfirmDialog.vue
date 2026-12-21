<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { GAME_KEYS, GAME_LABELS, WEEK_DAYS } from '../core/constants.ts'
import { gameEntrySummary } from '../core/format.ts'
import type { WeekContent } from '../core/types.ts'
import { focusWithoutScroll } from '../ui/dom.ts'
import { lockScroll, unlockScroll } from '../ui/scrollLock.ts'
import BaseIcon from './BaseIcon.vue'

const props = defineProps<{
  content: WeekContent
  version: number
  teacherName: string
  className: string
  range: string
  submitting: boolean
}>()

const emit = defineEmits<{ (e: 'confirm'): void; (e: 'cancel'): void }>()

const cancelBtn = ref<HTMLButtonElement | null>(null)

function cancel(): void {
  if (props.submitting) return
  emit('cancel')
}

function confirm(): void {
  if (props.submitting) return
  emit('confirm')
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') {
    event.preventDefault()
    cancel()
  }
}

onMounted(() => {
  lockScroll()
  window.addEventListener('keydown', onKeydown)
  void nextTick(() => focusWithoutScroll(cancelBtn.value))
})

onBeforeUnmount(() => {
  unlockScroll()
  window.removeEventListener('keydown', onKeydown)
})
</script>

<template>
  <Teleport to="body">
    <div class="modal-backdrop confirm-backdrop" @click.self="cancel">
      <section
        class="confirm-panel"
        role="dialog"
        aria-modal="true"
        aria-labelledby="confirm-dialog-title"
        aria-describedby="confirm-dialog-desc"
      >
        <header class="confirm-head">
          <div class="confirm-head-icon" aria-hidden="true">
            <BaseIcon name="lock" :size="22" />
          </div>
          <div class="confirm-head-text">
            <p class="eyebrow">确认前请再核对一次</p>
            <h2 id="confirm-dialog-title" class="confirm-title">确认本周计划？</h2>
            <p id="confirm-dialog-desc" class="confirm-desc">
              确认后会冻结已保存的 <strong>v{{ version }}</strong> 版本，生成一份只读快照。草稿版本不会改变，之后仍可继续编辑并再次确认。
            </p>
          </div>
        </header>

        <div class="confirm-body">
          <div class="confirm-meta">
            <span class="confirm-meta-item"><BaseIcon name="users" :size="15" />{{ className }}</span>
            <span class="confirm-meta-item"><BaseIcon name="calendar" :size="15" />{{ range }}</span>
            <span class="confirm-meta-pill">草稿 v{{ version }}</span>
            <span class="confirm-meta-pill">确认人：{{ teacherName }}</span>
          </div>

          <section class="confirm-section" aria-labelledby="confirm-days-title">
            <h3 id="confirm-days-title" class="confirm-section-title">五日安排</h3>
            <ul class="confirm-days">
              <li v-for="(day, index) in content.days" :key="day.date" class="confirm-day">
                <div class="confirm-day-label">
                  <strong>{{ WEEK_DAYS[index]?.weekday }}</strong>
                  <span>{{ WEEK_DAYS[index]?.monthDay }}</span>
                </div>
                <div class="confirm-day-content">
                  <p>
                    <em>晨谈</em>
                    <span :class="{ empty: day.morning_talk_topic.trim() === '' }">{{
                      day.morning_talk_topic.trim() === '' ? '留空' : day.morning_talk_topic
                    }}</span>
                  </p>
                  <p>
                    <em>活动</em>
                    <span :class="{ empty: day.group_activity_theme.trim() === '' }">{{
                      day.group_activity_theme.trim() === '' ? '留空' : day.group_activity_theme
                    }}</span>
                  </p>
                </div>
              </li>
            </ul>
          </section>

          <section class="confirm-section" aria-labelledby="confirm-games-title">
            <h3 id="confirm-games-title" class="confirm-section-title">游戏安排</h3>
            <ul class="confirm-games">
              <li v-for="key in GAME_KEYS" :key="key" class="confirm-game" :class="{ empty: !content.games[key] }">
                <span class="confirm-game-label">{{ GAME_LABELS[key] }}</span>
                <span class="confirm-game-value">{{ gameEntrySummary(content.games[key]) }}</span>
              </li>
            </ul>
          </section>

          <p class="confirm-note">
            <BaseIcon name="info" :size="16" />
            <span>确认的是已保存的内容，不会把当前草稿一起提交；搭班老师刷新后可在「确认记录」中回看，模拟服务重启后清空。</span>
          </p>
        </div>

        <footer class="confirm-foot">
          <button ref="cancelBtn" type="button" class="btn btn-ghost" :disabled="submitting" @click="cancel">
            再核对一下
          </button>
          <button type="button" class="btn btn-pine" :disabled="submitting" @click="confirm">
            <span v-if="submitting" class="spinner spinner-light" aria-hidden="true"></span>
            <BaseIcon v-else name="check-circle" :size="19" />
            <span>{{ submitting ? '正在生成快照…' : '确认并生成快照' }}</span>
          </button>
        </footer>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.confirm-backdrop {
  z-index: 90;
}

.confirm-panel {
  width: min(660px, 100%);
  max-height: min(88dvh, 860px);
  display: flex;
  flex-direction: column;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 26px;
  box-shadow: var(--shadow-modal);
  animation: panelIn 0.22s ease-out;
  overflow: hidden;
}

.confirm-head {
  display: flex;
  align-items: flex-start;
  gap: 14px;
  padding: 24px 26px 16px;
  flex: none;
}

.confirm-head-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 46px;
  height: 46px;
  border-radius: 15px;
  background: var(--emerald-soft);
  color: var(--emerald-deep);
  flex: none;
}

.confirm-head-text {
  min-width: 0;
}

.confirm-title {
  margin-top: 2px;
  font-size: 22px;
  font-weight: 800;
  color: var(--pine);
  line-height: 1.4;
}

.confirm-desc {
  margin-top: 6px;
  font-size: 13.5px;
  line-height: 1.7;
  color: var(--ink-soft);
}

.confirm-desc strong {
  color: var(--emerald-deep);
}

.confirm-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 2px 26px 18px;
  overscroll-behavior: contain;
}

.confirm-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 8px;
  margin-bottom: 16px;
}

.confirm-meta-item {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--ink-soft);
}

.confirm-meta-pill {
  padding: 2px 9px;
  border-radius: 999px;
  background: var(--surface-tint);
  border: 1px solid var(--line);
  font-size: 12px;
  font-weight: 600;
  color: var(--ink-soft);
}

.confirm-section {
  margin-top: 16px;
}

.confirm-section-title {
  font-size: 13px;
  font-weight: 800;
  color: var(--ink);
  letter-spacing: 0.02em;
  margin-bottom: 8px;
}

.confirm-days {
  display: flex;
  flex-direction: column;
  border: 1px solid var(--line);
  border-radius: 16px;
  background: var(--surface-input);
  overflow: hidden;
}

.confirm-day {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 11px 13px;
  border-top: 1px dashed var(--line);
}

.confirm-day:first-child {
  border-top: none;
}

.confirm-day-label {
  flex: none;
  width: 62px;
  display: flex;
  flex-direction: column;
  line-height: 1.4;
}

.confirm-day-label strong {
  font-size: 13px;
  font-weight: 800;
  color: var(--pine);
}

.confirm-day-label span {
  font-size: 11px;
  color: var(--ink-muted);
  font-variant-numeric: tabular-nums;
}

.confirm-day-content {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.confirm-day-content p {
  display: flex;
  align-items: flex-start;
  gap: 7px;
  font-size: 13px;
  line-height: 1.65;
  color: var(--ink);
  min-width: 0;
}

.confirm-day-content em {
  flex: none;
  font-style: normal;
  font-size: 10.5px;
  font-weight: 700;
  color: var(--ink-muted);
  background: rgba(232, 222, 203, 0.5);
  border-radius: 5px;
  padding: 1px 5px;
  margin-top: 3px;
}

.confirm-day-content p > span {
  min-width: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: break-word;
}

.confirm-day-content p > span.empty {
  color: var(--ink-faint);
}

.confirm-games {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}

.confirm-game {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 9px 11px;
  border-radius: 13px;
  border: 1px solid var(--line);
  background: var(--surface-input);
  min-width: 0;
}

.confirm-game.empty {
  border-style: dashed;
  background: transparent;
}

.confirm-game-label {
  font-size: 11.5px;
  font-weight: 700;
  color: var(--ink-muted);
}

.confirm-game-value {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--ink);
  line-height: 1.55;
  overflow-wrap: anywhere;
}

.confirm-game.empty .confirm-game-value {
  color: var(--ink-faint);
  font-weight: 500;
}

.confirm-note {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin-top: 16px;
  padding: 10px 12px;
  border-radius: 13px;
  background: var(--emerald-tint);
  color: #2c5447;
  font-size: 12.5px;
  line-height: 1.65;
}

.confirm-note .base-icon {
  margin-top: 2px;
  flex: none;
}

.confirm-foot {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 10px;
  padding: 14px 26px calc(18px + env(safe-area-inset-bottom));
  border-top: 1px solid var(--line);
  background: rgba(255, 253, 248, 0.96);
  flex: none;
}

.confirm-foot .btn {
  min-height: 48px;
  padding: 0 20px;
}

@media (max-width: 720px) {
  .confirm-backdrop {
    align-items: stretch;
    padding: 0;
  }

  .confirm-panel {
    width: 100%;
    height: 100dvh;
    max-height: none;
    border-radius: 0;
    border: none;
  }

  .confirm-head {
    padding: calc(16px + env(safe-area-inset-top)) 16px 12px;
    gap: 11px;
  }

  .confirm-head-icon {
    width: 40px;
    height: 40px;
    border-radius: 13px;
  }

  .confirm-title {
    font-size: 19px;
  }

  .confirm-desc {
    font-size: 12.5px;
    line-height: 1.65;
  }

  .confirm-body {
    padding: 2px 16px 16px;
  }

  .confirm-days {
    border-radius: 14px;
  }

  .confirm-day {
    padding: 10px 11px;
    gap: 9px;
  }

  .confirm-day-label {
    width: 52px;
  }

  .confirm-games {
    grid-template-columns: 1fr;
  }

  .confirm-foot {
    flex-direction: column-reverse;
    align-items: stretch;
    padding: 10px 16px calc(12px + env(safe-area-inset-bottom));
    gap: 8px;
  }

  .confirm-foot .btn {
    width: 100%;
    min-height: 48px;
  }
}
</style>
