<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { confirmantName } from '../core/constants.ts'
import { formatDateTime } from '../core/format.ts'
import type { SnapshotViewState } from '../core/state.ts'
import { focusWithoutScroll } from '../ui/dom.ts'
import { lockScroll, unlockScroll } from '../ui/scrollLock.ts'
import BaseIcon from './BaseIcon.vue'
import WeekDaysBoard from './WeekDaysBoard.vue'
import WeekGamesList from './WeekGamesList.vue'

const props = defineProps<{ view: SnapshotViewState }>()
const emit = defineEmits<{ (e: 'close'): void; (e: 'retry', confirmationId: string): void }>()

const closeBtn = ref<HTMLButtonElement | null>(null)
const snapshot = computed(() => props.view.snapshot)
const titleText = computed(() =>
  snapshot.value ? `v${snapshot.value.version} 周计划快照` : '确认快照',
)

function close(): void {
  emit('close')
}

function retry(): void {
  emit('retry', props.view.confirmationId)
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') {
    event.preventDefault()
    close()
  }
}

onMounted(() => {
  lockScroll()
  window.addEventListener('keydown', onKeydown)
  void nextTick(() => focusWithoutScroll(closeBtn.value))
})

onBeforeUnmount(() => {
  unlockScroll()
  window.removeEventListener('keydown', onKeydown)
})
</script>

<template>
  <Teleport to="body">
    <div class="modal-backdrop snapshot-backdrop" @click.self="close">
      <section
        class="snapshot-sheet"
        role="dialog"
        aria-modal="true"
        aria-labelledby="snapshot-title"
        :aria-busy="view.status === 'loading'"
      >
        <header class="snapshot-head">
          <div class="snapshot-head-text">
            <p class="eyebrow snapshot-eyebrow">
              <BaseIcon name="lock" :size="14" />
              <span>只读快照 · 历史确认</span>
            </p>
            <h2 id="snapshot-title" class="snapshot-title">{{ titleText }}</h2>
          </div>
          <button ref="closeBtn" type="button" class="icon-btn snapshot-close" aria-label="关闭快照" @click="close">
            <BaseIcon name="close" :size="20" />
          </button>
        </header>

        <div class="snapshot-body">
          <div v-if="view.status === 'loading'" class="snapshot-state" role="status">
            <span class="spinner snapshot-spinner" aria-hidden="true"></span>
            <p class="snapshot-state-title">正在载入只读快照…</p>
            <p class="snapshot-state-sub">正在读取确认时冻结的内容</p>
          </div>

          <div v-else-if="view.status === 'error'" class="snapshot-state" role="alert">
            <span class="snapshot-state-icon error" aria-hidden="true"><BaseIcon name="alert" :size="24" /></span>
            <p class="snapshot-state-title">暂时无法打开这份快照</p>
            <p class="snapshot-state-sub">{{ view.error || '请稍后重试。' }}</p>
            <div class="snapshot-state-actions">
              <button type="button" class="btn btn-primary" @click="retry">
                <BaseIcon name="refresh" :size="17" />
                <span>重新载入</span>
              </button>
              <button type="button" class="btn btn-ghost" @click="close">关闭</button>
            </div>
          </div>

          <template v-else-if="snapshot">
            <div class="snapshot-readonly-bar">
              <BaseIcon name="lock" :size="15" />
              <span>只读内容 · 冻结于确认时刻，不会随后续编辑改变</span>
            </div>

            <dl class="snapshot-meta">
              <div class="snapshot-meta-item">
                <dt>确认序号</dt>
                <dd>第 {{ snapshot.confirmation_version }} 次确认</dd>
              </div>
              <div class="snapshot-meta-item">
                <dt>冻结版本</dt>
                <dd>草稿 v{{ snapshot.version }}</dd>
              </div>
              <div class="snapshot-meta-item">
                <dt>确认人</dt>
                <dd>{{ confirmantName(snapshot.confirmed_by) }}</dd>
              </div>
              <div class="snapshot-meta-item">
                <dt>确认时间</dt>
                <dd>
                  <time :datetime="snapshot.confirmed_at">{{ formatDateTime(snapshot.confirmed_at) }}</time>
                </dd>
              </div>
            </dl>

            <section class="snapshot-section" aria-labelledby="snapshot-days-title">
              <header class="snapshot-section-head">
                <h3 id="snapshot-days-title" class="snapshot-section-title">五日安排</h3>
                <span class="snapshot-section-sub">周一至周五 · 晨谈与集体活动</span>
              </header>
              <WeekDaysBoard :content="snapshot.content" />
            </section>

            <section class="snapshot-section" aria-labelledby="snapshot-games-title">
              <header class="snapshot-section-head">
                <h3 id="snapshot-games-title" class="snapshot-section-title">本周游戏</h3>
                <span class="snapshot-section-sub">四项游戏安排与日期</span>
              </header>
              <WeekGamesList :games="snapshot.content.games" />
            </section>
          </template>
        </div>

        <footer class="snapshot-foot">
          <span class="snapshot-foot-note">
            <BaseIcon name="lock" :size="14" />
            <span>只读模式，不可修改</span>
          </span>
          <button type="button" class="btn btn-ghost snapshot-foot-close" @click="close">关闭</button>
        </footer>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.snapshot-backdrop {
  z-index: 85;
}

.snapshot-sheet {
  width: min(960px, 100%);
  max-height: 90dvh;
  display: flex;
  flex-direction: column;
  background: var(--bg-soft, #fbf8f1);
  background: #fbf8f1;
  border: 1px solid var(--line);
  border-radius: 26px;
  box-shadow: var(--shadow-modal);
  animation: panelIn 0.22s ease-out;
  overflow: hidden;
}

.snapshot-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 20px 24px 14px;
  background: var(--surface);
  border-bottom: 1px solid var(--line);
  flex: none;
}

.snapshot-head-text {
  min-width: 0;
}

.snapshot-eyebrow {
  color: var(--emerald-strong);
}

.snapshot-title {
  margin-top: 3px;
  font-size: 21px;
  font-weight: 800;
  color: var(--pine);
  line-height: 1.4;
}

.snapshot-close {
  flex: none;
  background: var(--surface-tint);
}

.snapshot-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 18px 24px 24px;
  overscroll-behavior: contain;
  background: #fbf8f1;
}

.snapshot-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  text-align: center;
  gap: 8px;
  padding: 56px 16px;
  min-height: 280px;
}

.snapshot-spinner {
  width: 26px;
  height: 26px;
  border-color: var(--emerald);
  border-right-color: transparent;
  margin-bottom: 4px;
}

.snapshot-state-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 52px;
  height: 52px;
  border-radius: 50%;
  margin-bottom: 4px;
}

.snapshot-state-icon.error {
  background: var(--danger-soft);
  color: var(--danger);
}

.snapshot-state-title {
  font-size: 16px;
  font-weight: 800;
  color: var(--pine);
}

.snapshot-state-sub {
  font-size: 13px;
  color: var(--ink-muted);
  line-height: 1.65;
  max-width: 360px;
  overflow-wrap: anywhere;
}

.snapshot-state-actions {
  display: flex;
  gap: 10px;
  margin-top: 10px;
}

.snapshot-readonly-bar {
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 8px 12px;
  border-radius: 12px;
  background: var(--emerald-soft);
  color: var(--emerald-deep);
  font-size: 12.5px;
  font-weight: 600;
  line-height: 1.55;
}

.snapshot-meta {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
  margin: 14px 0 0;
}

.snapshot-meta-item {
  padding: 11px 12px;
  border-radius: 14px;
  background: var(--surface);
  border: 1px solid var(--line);
  min-width: 0;
}

.snapshot-meta-item dt {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--ink-muted);
  line-height: 1.5;
}

.snapshot-meta-item dd {
  margin: 3px 0 0;
  font-size: 14px;
  font-weight: 800;
  color: var(--pine);
  line-height: 1.5;
  overflow-wrap: anywhere;
  font-variant-numeric: tabular-nums;
}

.snapshot-section {
  margin-top: 22px;
}

.snapshot-section-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 10px;
}

.snapshot-section-title {
  font-size: 16.5px;
  font-weight: 800;
  color: var(--pine);
  line-height: 1.4;
}

.snapshot-section-sub {
  font-size: 12px;
  color: var(--ink-muted);
}

.snapshot-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 24px calc(12px + env(safe-area-inset-bottom));
  background: var(--surface);
  border-top: 1px solid var(--line);
  flex: none;
}

.snapshot-foot-note {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  color: var(--ink-muted);
  font-weight: 600;
}

.snapshot-foot-close {
  min-height: 44px;
  min-width: 104px;
}

@media (max-width: 900px) {
  .snapshot-meta {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 720px) {
  .snapshot-backdrop {
    align-items: stretch;
  }

  .snapshot-sheet {
    width: 100%;
    height: 100dvh;
    max-height: none;
    border-radius: 0;
    border: none;
  }

  .snapshot-head {
    padding: calc(14px + env(safe-area-inset-top)) 16px 10px;
    align-items: center;
  }

  .snapshot-title {
    font-size: 18px;
  }

  .snapshot-body {
    padding: 12px 16px 20px;
  }

  .snapshot-meta {
    gap: 8px;
    margin-top: 10px;
  }

  .snapshot-meta-item {
    padding: 9px 10px;
    border-radius: 12px;
  }

  .snapshot-meta-item dd {
    font-size: 13px;
  }

  .snapshot-section {
    margin-top: 18px;
  }

  .snapshot-section-head {
    flex-direction: column;
    gap: 1px;
    margin-bottom: 8px;
  }

  .snapshot-section-title {
    font-size: 16px;
  }

  .snapshot-foot {
    padding: 10px 16px calc(10px + env(safe-area-inset-bottom));
  }

  .snapshot-foot-close {
    min-height: 46px;
    min-width: 110px;
  }
}
</style>
