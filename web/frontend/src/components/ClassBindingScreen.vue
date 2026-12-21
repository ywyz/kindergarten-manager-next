<script setup lang="ts">
import { computed, ref } from 'vue'
import { weekRangeLabel } from '../core/format.ts'
import type { PlanState } from '../core/state.ts'
import BaseIcon from './BaseIcon.vue'
import BotanicalMark from './BotanicalMark.vue'

const props = defineProps<{ state: PlanState }>()
const emit = defineEmits<{
  (e: 'select', classId: string): void
  (e: 'logout'): void
  (e: 'discard-stash'): void
}>()

const context = computed(() => props.state.context)
const classes = computed(() => context.value?.classes ?? [])
const selectedId = ref<string | null>(null)

const sameTeacherStash = computed(() => {
  const stash = props.state.stash
  const ctx = context.value
  if (!stash || !ctx || stash.teacher_id !== ctx.teacher_id) return null
  return stash
})

const stashCanRestore = computed(() => {
  const stash = sameTeacherStash.value
  if (!stash) return false
  return classes.value.some((item) => item.class_id === stash.class_id)
})

function choose(classId: string): void {
  if (props.state.classPending) return
  selectedId.value = classId
}

function confirmBinding(): void {
  if (props.state.classPending || !selectedId.value) return
  emit('select', selectedId.value)
}
</script>

<template>
  <div v-if="context" class="class-page">
    <div class="class-shell">
      <section class="class-intro" aria-labelledby="class-heading">
        <svg class="intro-art" viewBox="0 0 360 360" fill="none" aria-hidden="true" focusable="false">
          <circle cx="268" cy="92" r="62" stroke="#E7A26B" stroke-width="1.6" opacity="0.75" />
          <circle cx="268" cy="92" r="40" fill="#F9E3CD" opacity="0.7" />
          <g stroke="#D98B51" stroke-width="1.6" stroke-linecap="round" opacity="0.75">
            <path d="M268 12v16M268 156v16M188 92h16M332 92h16M211 35l11 11M314 138l11 11M325 35l-11 11M222 138l-11 11" />
          </g>
          <path d="M28 308c64-12 112-46 142-104 12-23 20-48 24-76" stroke="#2C8B74" stroke-width="1.8" stroke-linecap="round" opacity="0.8" />
          <path d="M92 292c-2-26-12-46-32-60-8 24-2 44 32 60z" fill="#BFE1D4" opacity="0.85" />
          <path d="M126 272c16-22 18-44 8-66-20 14-26 36-8 66z" fill="#8CC7B4" opacity="0.8" />
          <path d="M162 224c-4-25-16-42-36-52-5 24 4 42 36 52z" fill="#D7EBE3" opacity="0.95" />
          <path d="M200 168c16-17 21-36 15-56-20 10-28 30-15 56z" fill="#F4C59C" opacity="0.85" />
          <circle cx="58" cy="248" r="3" fill="#E89255" opacity="0.7" />
          <circle cx="318" cy="220" r="2.5" fill="#2C8B74" opacity="0.55" />
          <circle cx="338" cy="248" r="4" fill="#F2B584" opacity="0.7" />
        </svg>

        <div class="intro-brand">
          <BotanicalMark :size="40" />
          <span class="intro-school">教师共享周计划</span>
        </div>

        <h1 id="class-heading" class="intro-title">选择班级</h1>
        <p class="intro-desc">每位老师选择自己任教的班级。</p>
      </section>

      <section class="class-panel" aria-label="选择任教班级">
        <header class="panel-head">
          <h2 class="panel-title">{{ context.school }}</h2>
          <p class="panel-sub">{{ context.name }}</p>
        </header>

        <div class="sim-banner" role="note">
          <p class="sim-banner-title">
            <BaseIcon name="info" :size="17" />
            <strong>隔离试用 · 仅使用模拟数据</strong>
          </p>
          <p class="sim-banner-hint">请选择你任教的班级；确认绑定后不能更换，请核对后再提交。</p>
        </div>

        <div v-if="sameTeacherStash" class="banner banner-warning small-banner stash-banner" role="status">
          <BaseIcon name="alert" :size="17" />
          <div class="stash-body">
            <p v-if="stashCanRestore">
              <strong>你有一份保留的草稿（{{ sameTeacherStash.class_name }} · {{ weekRangeLabel(sameTeacherStash.week_start) }}）。</strong>
              选择同一班级并确认可恢复；选择其他班级不会带入。
            </p>
            <p v-else>
              <strong>保留的草稿属于原班级，当前不可选，不会被恢复。</strong>
            </p>
            <button
              type="button"
              class="text-btn small danger stash-discard"
              :disabled="state.classPending"
              @click="emit('discard-stash')"
            >
              <BaseIcon name="eraser" :size="14" />
              <span>放弃保留的草稿</span>
            </button>
          </div>
        </div>

        <div v-if="classes.length > 0" class="class-cards" :class="{ 'is-loading': state.classPending }">
          <button
            v-for="item in classes"
            :key="item.class_id"
            type="button"
            class="class-card"
            :class="{ 'is-selected': selectedId === item.class_id }"
            :aria-pressed="selectedId === item.class_id"
            :disabled="state.classPending"
            @click="choose(item.class_id)"
          >
            <span class="class-icon" aria-hidden="true"><BaseIcon name="users" :size="19" /></span>
            <span class="class-name">{{ item.display_name }}</span>
            <span class="class-radio" aria-hidden="true"></span>
          </button>
        </div>
        <div v-else class="empty-classes" role="status">
          <BaseIcon name="info" :size="19" />
          <p>暂无可选班级，请联系园所管理员。</p>
        </div>

        <p v-if="state.classError" class="class-error" role="alert">
          <BaseIcon name="alert" :size="16" />
          <span>{{ state.classError }}</span>
        </p>

        <div class="class-actions">
          <button type="button" class="btn btn-ghost" :disabled="state.classPending" @click="emit('logout')">
            <BaseIcon name="switch" :size="17" />
            <span>退出登录</span>
          </button>
          <button
            type="button"
            class="btn btn-primary class-confirm"
            :disabled="state.classPending || !selectedId"
            @click="confirmBinding"
          >
            <span v-if="state.classPending" class="spinner spinner-light" aria-hidden="true"></span>
            <BaseIcon v-else name="check" :size="18" />
            <span>{{ state.classPending ? '正在绑定…' : '确认并进入' }}</span>
          </button>
        </div>
      </section>
    </div>
  </div>
</template>

<style scoped>
.class-page {
  position: relative;
  min-height: 100dvh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 36px var(--page-pad);
  overflow: hidden;
}

.class-shell {
  width: min(1020px, 100%);
  display: grid;
  grid-template-columns: minmax(0, 1.06fr) minmax(0, 0.94fr);
  align-items: center;
  gap: 48px;
}

.class-intro {
  position: relative;
  padding: 10px 4px;
  min-width: 0;
}

.intro-art {
  position: absolute;
  right: -16px;
  top: -48px;
  width: 280px;
  height: 280px;
  z-index: 0;
  pointer-events: none;
}

.class-intro > :not(.intro-art) {
  position: relative;
  z-index: 1;
}

.intro-brand {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 32px;
}

.intro-school {
  font-size: 16.5px;
  font-weight: 700;
  letter-spacing: 0.04em;
  color: var(--ink);
}

.intro-title {
  font-size: clamp(36px, 4.2vw, 50px);
  font-weight: 800;
  line-height: 1.3;
  letter-spacing: 0.02em;
  color: var(--pine);
  margin-bottom: 10px;
}

.intro-desc {
  max-width: 420px;
  font-size: 15px;
  line-height: 1.8;
  color: var(--ink-soft);
}

.class-panel {
  position: relative;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 28px;
  box-shadow: var(--shadow-lift);
  padding: 26px 24px 24px;
  min-width: 0;
}

.panel-head {
  margin-bottom: 12px;
}

.panel-title {
  font-size: 21px;
  font-weight: 800;
  color: var(--pine);
  line-height: 1.4;
  letter-spacing: 0.01em;
}

.panel-sub {
  margin-top: 1px;
  font-size: 13px;
  color: var(--ink-muted);
}

.sim-banner {
  margin-bottom: 12px;
  padding: 12px 13px;
  border-radius: 15px;
  background: var(--apricot-tint);
  border: 1px solid #efd5be;
  color: #6b3d1d;
}

.sim-banner-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 14px;
  line-height: 1.5;
  color: #57300f;
}

.sim-banner-title .base-icon {
  flex: none;
  color: var(--apricot-strong);
}

.sim-banner-title strong {
  font-weight: 800;
}

.sim-banner-hint {
  margin-top: 4px;
  font-size: 12.5px;
  line-height: 1.65;
  color: #5d3a1e;
}

.small-banner {
  margin-bottom: 10px;
  padding: 10px 11px;
  font-size: 12.5px;
  line-height: 1.6;
}

.small-banner > .base-icon {
  margin-top: 1px;
  flex: none;
}

.stash-banner strong {
  display: block;
  margin-bottom: 1px;
}

.stash-body {
  flex: 1;
  min-width: 0;
}

.stash-discard {
  margin-top: 4px;
  margin-left: -7px;
  min-height: 38px;
}

.class-cards {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.class-cards.is-loading {
  opacity: 0.65;
}

.class-card {
  display: flex;
  align-items: center;
  gap: 12px;
  width: 100%;
  min-height: 60px;
  padding: 10px 13px;
  text-align: left;
  border-radius: 16px;
  border: 1.5px solid var(--line);
  background: linear-gradient(135deg, #fffdf8 0%, var(--emerald-tint) 100%);
  transition: border-color 0.16s ease, box-shadow 0.16s ease, transform 0.16s ease;
  -webkit-tap-highlight-color: transparent;
}

.class-card:hover:not(:disabled) {
  border-color: var(--emerald);
  transform: translateY(-1px);
}

.class-card.is-selected {
  border-color: var(--emerald);
  box-shadow: 0 0 0 3px var(--emerald-soft);
  background: linear-gradient(135deg, #fffdf8 0%, #e7f3ed 100%);
}

.class-card:focus-visible {
  outline: none;
  border-color: var(--emerald);
  box-shadow: 0 0 0 3px var(--emerald-soft);
}

.class-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 38px;
  height: 38px;
  border-radius: 12px;
  background: var(--emerald-soft);
  color: var(--emerald-strong);
  flex: none;
}

.class-name {
  flex: 1;
  min-width: 0;
  font-size: 16px;
  font-weight: 800;
  color: var(--pine);
  line-height: 1.4;
  overflow-wrap: anywhere;
}

.class-radio {
  width: 20px;
  height: 20px;
  border-radius: 50%;
  border: 1.5px solid var(--line-strong);
  background: var(--surface-pure);
  position: relative;
  flex: none;
}

.class-card.is-selected .class-radio {
  border-color: var(--emerald);
}

.class-card.is-selected .class-radio::after {
  content: "";
  position: absolute;
  inset: 3.5px;
  border-radius: 50%;
  background: var(--emerald);
}

.empty-classes {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 12px;
  border-radius: 14px;
  border: 1px dashed var(--line-strong);
  background: var(--surface-input);
  color: var(--ink-muted);
  font-size: 13px;
  line-height: 1.65;
}

.empty-classes .base-icon {
  flex: none;
  margin-top: 1px;
}

.class-error {
  display: flex;
  align-items: flex-start;
  gap: 7px;
  margin-top: 10px;
  padding: 9px 11px;
  border-radius: 12px;
  background: var(--danger-soft);
  color: #7f2d20;
  font-size: 12.5px;
  line-height: 1.55;
  overflow-wrap: anywhere;
}

.class-error .base-icon {
  flex: none;
  margin-top: 1px;
}

.class-actions {
  display: flex;
  gap: 9px;
  margin-top: 14px;
}

.class-actions .btn {
  min-height: 48px;
  border-radius: 15px;
}

.class-actions .btn-ghost {
  flex: 0 0 auto;
  padding: 0 15px;
}

.class-confirm {
  flex: 1;
  min-width: 0;
}

@media (max-width: 900px) {
  .class-shell {
    gap: 28px;
  }

  .intro-art {
    width: 220px;
    height: 220px;
    right: -20px;
    top: -32px;
    opacity: 0.7;
  }

  .intro-brand {
    margin-bottom: 22px;
  }
}

@media (max-width: 760px) {
  .class-page {
    align-items: flex-start;
    padding: 12px 14px calc(16px + env(safe-area-inset-bottom));
  }

  .class-shell {
    grid-template-columns: 1fr;
    gap: 10px;
  }

  .class-intro {
    padding: 2px 2px 0;
  }

  .intro-art,
  .intro-brand {
    display: none;
  }

  .intro-title {
    font-size: 24px;
    line-height: 1.3;
    margin-bottom: 3px;
  }

  .intro-desc {
    max-width: none;
    font-size: 12.5px;
    line-height: 1.55;
  }

  .class-panel {
    padding: 13px 14px 14px;
    border-radius: 20px;
    box-shadow: 0 12px 30px -24px rgba(32, 59, 50, 0.45);
  }

  .panel-head {
    margin-bottom: 8px;
  }

  .panel-title {
    font-size: 17px;
  }

  .panel-sub {
    font-size: 12px;
  }

  .sim-banner {
    margin-bottom: 9px;
    padding: 9px 10px;
    border-radius: 12px;
  }

  .sim-banner-title {
    font-size: 13px;
    gap: 5px;
  }

  .sim-banner-hint {
    margin-top: 2px;
    font-size: 11.5px;
    line-height: 1.5;
  }

  .small-banner {
    margin-bottom: 8px;
    padding: 8px 9px;
    font-size: 12px;
    line-height: 1.55;
  }

  .class-card {
    min-height: 54px;
    padding: 8px 12px;
    border-radius: 14px;
  }

  .class-name {
    font-size: 15px;
  }

  .class-actions {
    flex-direction: column-reverse;
    gap: 7px;
    margin-top: 10px;
  }

  .class-actions .btn {
    width: 100%;
    min-height: 46px;
  }
}
</style>
