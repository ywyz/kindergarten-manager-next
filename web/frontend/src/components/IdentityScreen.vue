<script setup lang="ts">
import { computed } from 'vue'
import { TEACHERS, TEACHER_ORDER, teacherName } from '../core/constants.ts'
import type { PlanState } from '../core/state.ts'
import type { TeacherKey } from '../core/types.ts'
import BaseIcon from './BaseIcon.vue'
import BotanicalMark from './BotanicalMark.vue'

const props = defineProps<{ state: PlanState }>()
const emit = defineEmits<{ (e: 'select', teacher: TeacherKey): void }>()

const stashName = computed(() => (props.state.stash ? teacherName(props.state.stash.teacher) : ''))
const stashPending = computed(() => Boolean(props.state.stash?.pending))

function select(teacher: TeacherKey): void {
  if (props.state.identityPending) return
  emit('select', teacher)
}
</script>

<template>
  <div class="identity-page">
    <div class="identity-shell">
      <section class="identity-intro" aria-labelledby="identity-heading">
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
          <circle cx="40" cy="92" r="2.5" fill="#2C8B74" opacity="0.4" />
        </svg>

        <div class="intro-brand">
          <BotanicalMark :size="42" />
          <div class="intro-brand-text">
            <span class="intro-school">向日葵幼儿园</span>
            <span class="intro-class">中一班 · 2026 学年第一学期</span>
          </div>
        </div>

        <p class="intro-kicker">
          <BaseIcon name="leaf" :size="15" />
          <span>第 17 周 · 12月21日 – 12月25日</span>
        </p>
        <h1 id="identity-heading" class="intro-title">共享周计划</h1>
        <p class="intro-desc">本周晨谈、集体活动与游戏安排</p>
      </section>

      <section class="identity-panel" aria-label="选择身份">
        <header class="panel-head">
          <h2 class="panel-title">选择你的身份</h2>
        </header>

        <div class="sim-banner" role="note">
          <p class="sim-banner-title">
            <BaseIcon name="info" :size="18" />
            <strong>本机模拟 · 请勿填写真实信息</strong>
          </p>
          <p class="sim-banner-hint">打开两个标签页，分别选择一位老师。保存后，请搭班老师点刷新。</p>
          <p class="sim-banner-note">内容仅保存在本次模拟中，服务重启后清空，请及时保存草稿。</p>
        </div>

        <div v-if="state.identityNotice" class="banner banner-warning identity-banner" role="status">
          <BaseIcon name="info" :size="18" />
          <p>{{ state.identityNotice }}</p>
        </div>

        <div v-if="state.stash" class="banner banner-warning identity-banner identity-stash" role="status">
          <BaseIcon name="alert" :size="18" />
          <p>
            <strong>{{ stashName }}有一份{{ stashPending ? '待核实结果的操作与未保存草稿' : '未保存的草稿' }}已保留。</strong>
            重新选择{{ stashName }}可继续处理；选择另一位老师将放弃这些内容。
          </p>
        </div>

        <div class="teacher-cards" :class="{ 'is-loading': Boolean(state.identityPending) }">
          <button
            v-for="key in TEACHER_ORDER"
            :key="key"
            type="button"
            class="teacher-card"
            :class="[
              `tone-${TEACHERS[key].tone}`,
              {
                'is-selected': state.identityPending === key,
                'is-busy': Boolean(state.identityPending) && state.identityPending !== key,
                'is-resume': state.stash?.teacher === key,
              },
            ]"
            :disabled="Boolean(state.identityPending)"
            :aria-busy="state.identityPending === key"
            :aria-label="`选择${TEACHERS[key].name}进入共享周计划`"
            @click="select(key)"
          >
            <span class="teacher-avatar" aria-hidden="true">
              <span class="teacher-avatar-char">{{ TEACHERS[key].avatarChar }}</span>
              <span class="teacher-avatar-badge">
                <BaseIcon :name="key === 'a' ? 'leaf' : 'sun'" :size="13" />
              </span>
            </span>
            <span class="teacher-info">
              <span class="teacher-name-row">
                <span class="teacher-name">{{ TEACHERS[key].name }}</span>
                <span v-if="state.stash?.teacher === key" class="teacher-resume-tag">继续处理</span>
              </span>
              <span class="teacher-sub">中一班教师</span>
            </span>
            <span class="teacher-go" aria-hidden="true">
              <span v-if="state.identityPending === key" class="spinner"></span>
              <BaseIcon v-else name="arrow-right" :size="19" />
            </span>
            <span v-if="state.identityPending === key" class="sr-only">正在进入{{ TEACHERS[key].name }}的共享周计划</span>
          </button>
        </div>

        <p v-if="state.identityError" class="identity-error" role="alert">
          <BaseIcon name="alert" :size="17" />
          <span>{{ state.identityError }}</span>
        </p>
      </section>
    </div>
  </div>
</template>

<style scoped>
.identity-page {
  position: relative;
  min-height: 100dvh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 40px var(--page-pad);
  overflow: hidden;
}

.identity-shell {
  width: min(1080px, 100%);
  display: grid;
  grid-template-columns: minmax(0, 1.08fr) minmax(0, 0.92fr);
  align-items: center;
  gap: 52px;
}

.identity-intro {
  position: relative;
  padding: 12px 4px;
  min-width: 0;
}

.intro-art {
  position: absolute;
  right: -18px;
  top: -44px;
  width: 296px;
  height: 296px;
  z-index: 0;
  pointer-events: none;
}

.identity-intro > :not(.intro-art) {
  position: relative;
  z-index: 1;
}

.intro-brand {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 38px;
}

.intro-brand-text {
  display: flex;
  flex-direction: column;
  line-height: 1.4;
  min-width: 0;
}

.intro-school {
  font-size: 17px;
  font-weight: 700;
  letter-spacing: 0.04em;
  color: var(--ink);
}

.intro-class {
  font-size: 12.5px;
  color: var(--ink-muted);
}

.intro-kicker {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 6px 12px;
  border-radius: 999px;
  background: rgba(255, 253, 248, 0.82);
  border: 1px solid rgba(214, 201, 179, 0.7);
  font-size: 12.5px;
  font-weight: 600;
  color: var(--emerald-strong);
  margin-bottom: 16px;
}

.intro-title {
  font-size: clamp(38px, 4.4vw, 52px);
  font-weight: 800;
  line-height: 1.3;
  letter-spacing: 0.02em;
  color: var(--pine);
  margin-bottom: 10px;
}

.intro-desc {
  max-width: 420px;
  font-size: 15.5px;
  line-height: 1.8;
  color: var(--ink-soft);
}

/* Panel */
.identity-panel {
  position: relative;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 28px;
  box-shadow: var(--shadow-lift);
  padding: 28px 26px 24px;
  min-width: 0;
}

.panel-head {
  margin-bottom: 14px;
}

.panel-title {
  font-size: 22px;
  font-weight: 800;
  color: var(--pine);
  line-height: 1.4;
  letter-spacing: 0.01em;
}

.sim-banner {
  margin-bottom: 16px;
  padding: 13px 14px;
  border-radius: 16px;
  background: var(--apricot-tint);
  border: 1px solid #efd5be;
  color: #6b3d1d;
}

.sim-banner-title {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 14.5px;
  line-height: 1.5;
  color: #57300f;
}

.sim-banner-title .base-icon {
  flex: none;
  color: var(--apricot-strong);
}

.sim-banner-title strong {
  font-weight: 800;
  letter-spacing: 0.01em;
}

.sim-banner-hint {
  margin-top: 6px;
  font-size: 13px;
  line-height: 1.65;
  color: #5d3a1e;
}

.sim-banner-note {
  margin-top: 3px;
  font-size: 12px;
  line-height: 1.6;
  color: #85583a;
}

.identity-banner {
  margin-bottom: 12px;
}

.identity-stash strong {
  display: block;
  margin-bottom: 1px;
}

.teacher-cards {
  display: flex;
  flex-direction: column;
  gap: 11px;
}

.teacher-card {
  --tone: var(--emerald);
  --tone-deep: var(--emerald-deep);
  --tone-soft: var(--emerald-soft);
  --tone-tint: var(--emerald-tint);
  position: relative;
  display: flex;
  align-items: center;
  gap: 14px;
  width: 100%;
  min-height: 92px;
  padding: 14px 15px 14px 17px;
  text-align: left;
  border-radius: 20px;
  border: 1.5px solid var(--line);
  background: linear-gradient(135deg, #fffdf8 0%, var(--tone-tint) 100%);
  box-shadow: 0 1px 2px rgba(32, 59, 50, 0.03);
  transition: transform 0.18s ease, box-shadow 0.18s ease, border-color 0.18s ease, opacity 0.18s ease;
  -webkit-tap-highlight-color: transparent;
}

.teacher-card.tone-apricot {
  --tone: #d47e43;
  --tone-deep: var(--apricot-ink);
  --tone-soft: var(--apricot-soft);
  --tone-tint: var(--apricot-tint);
}

.teacher-card:hover:not(:disabled) {
  transform: translateY(-2px);
  border-color: var(--tone);
  box-shadow: 0 16px 32px -22px rgba(32, 59, 50, 0.45);
}

.teacher-card:active:not(:disabled) {
  transform: translateY(0);
}

.teacher-card:focus-visible {
  outline: none;
  border-color: var(--tone);
  box-shadow: 0 0 0 3px var(--tone-soft), 0 16px 32px -22px rgba(32, 59, 50, 0.4);
}

.teacher-card.is-selected {
  border-color: var(--tone);
  box-shadow: 0 0 0 3px var(--tone-soft);
}

.teacher-card.is-busy {
  opacity: 0.5;
}

.teacher-card.is-resume {
  border-color: var(--tone);
}

.teacher-avatar {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 54px;
  height: 54px;
  border-radius: 50%;
  flex: none;
  background: var(--tone);
  color: #fffdf7;
  box-shadow: inset 0 -3px 0 rgba(0, 0, 0, 0.08);
}

.teacher-card.tone-apricot .teacher-avatar {
  background: #f0a76d;
  color: #4b2a15;
}

.teacher-avatar-char {
  font-size: 22px;
  font-weight: 800;
  line-height: 1;
}

.teacher-avatar-badge {
  position: absolute;
  right: -3px;
  bottom: -2px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 23px;
  height: 23px;
  border-radius: 50%;
  background: var(--surface);
  color: var(--tone-deep);
  border: 1px solid var(--tone-soft);
  box-shadow: 0 2px 5px rgba(32, 59, 50, 0.12);
}

.teacher-info {
  display: flex;
  flex-direction: column;
  min-width: 0;
  flex: 1;
  gap: 2px;
}

.teacher-name-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.teacher-name {
  font-size: 19px;
  font-weight: 800;
  color: var(--pine);
  line-height: 1.4;
  letter-spacing: 0.02em;
}

.teacher-resume-tag {
  padding: 1px 8px;
  border-radius: 999px;
  background: var(--apricot-soft);
  color: var(--apricot-ink);
  font-size: 11px;
  font-weight: 700;
}

.teacher-sub {
  font-size: 13px;
  color: var(--ink-soft);
  line-height: 1.55;
}

.teacher-go {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 38px;
  height: 38px;
  border-radius: 50%;
  flex: none;
  background: rgba(255, 253, 248, 0.85);
  border: 1px solid var(--line);
  color: var(--tone-deep);
  transition: background-color 0.18s ease, color 0.18s ease, border-color 0.18s ease;
}

.teacher-card:hover:not(:disabled) .teacher-go {
  background: var(--tone);
  border-color: var(--tone);
  color: #fffdf7;
}

.teacher-card.tone-apricot:hover:not(:disabled) .teacher-go {
  color: #3f2412;
}

.identity-error {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin-top: 12px;
  padding: 10px 12px;
  border-radius: 12px;
  background: var(--danger-soft);
  color: #7f2d20;
  font-size: 13px;
  line-height: 1.55;
  overflow-wrap: anywhere;
}

.identity-error .base-icon {
  margin-top: 2px;
}

@media (max-width: 900px) {
  .identity-shell {
    gap: 32px;
  }

  .intro-art {
    right: -24px;
    top: -30px;
    width: 230px;
    height: 230px;
    opacity: 0.72;
  }

  .intro-brand {
    margin-bottom: 26px;
  }
}

@media (max-width: 760px) {
  .identity-page {
    align-items: flex-start;
    padding: 20px 16px calc(26px + env(safe-area-inset-bottom));
  }

  .identity-shell {
    grid-template-columns: 1fr;
    gap: 18px;
  }

  .identity-intro {
    padding: 2px 2px 0;
  }

  .intro-art {
    width: 74px;
    height: 74px;
    right: 0;
    top: -8px;
    opacity: 0.5;
  }

  .intro-brand {
    margin-bottom: 14px;
    gap: 10px;
    padding-right: 82px;
  }

  .intro-brand .botanical-mark {
    width: 36px;
    height: 36px;
  }

  .intro-school {
    font-size: 15px;
  }

  .intro-class {
    font-size: 11.5px;
  }

  .intro-kicker {
    margin-bottom: 10px;
    padding: 4px 10px;
    font-size: 12px;
  }

  .intro-title {
    font-size: 31px;
    line-height: 1.3;
    margin-bottom: 4px;
  }

  .intro-desc {
    font-size: 13.5px;
    line-height: 1.65;
  }

  .identity-panel {
    padding: 18px 15px 16px;
    border-radius: 23px;
  }

  .panel-head {
    margin-bottom: 11px;
  }

  .panel-title {
    font-size: 19px;
  }

  .sim-banner {
    margin-bottom: 13px;
    padding: 11px 12px;
    border-radius: 14px;
  }

  .sim-banner-title {
    font-size: 13.5px;
  }

  .sim-banner-hint {
    font-size: 12.5px;
    line-height: 1.6;
  }

  .sim-banner-note {
    font-size: 11.5px;
  }

  .teacher-card {
    min-height: 86px;
    padding: 12px 12px 12px 14px;
    gap: 12px;
    border-radius: 18px;
  }

  .teacher-avatar {
    width: 48px;
    height: 48px;
  }

  .teacher-avatar-char {
    font-size: 20px;
  }

  .teacher-name {
    font-size: 18px;
  }

  .teacher-go {
    width: 36px;
    height: 36px;
  }
}

@media (max-width: 340px) {
  .intro-brand {
    padding-right: 66px;
  }

  .intro-art {
    width: 60px;
    height: 60px;
    top: -6px;
  }

  .intro-title {
    font-size: 28px;
  }

  .identity-panel {
    padding: 16px 13px 14px;
  }

  .teacher-card {
    gap: 10px;
    padding-left: 11px;
  }

  .teacher-avatar {
    width: 44px;
    height: 44px;
  }

  .teacher-name {
    font-size: 17px;
  }
}
</style>
