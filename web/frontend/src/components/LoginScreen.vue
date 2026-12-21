<script setup lang="ts">
import { computed, ref } from 'vue'
import { weekRangeLabel } from '../core/format.ts'
import type { PlanState } from '../core/state.ts'
import BaseIcon from './BaseIcon.vue'
import BotanicalMark from './BotanicalMark.vue'

const props = defineProps<{ state: PlanState }>()
const emit = defineEmits<{
  (e: 'login', code: string): void
  (e: 'retry'): void
  (e: 'discard-stash'): void
}>()

const code = ref('')

const stashPending = computed(() => Boolean(props.state.stash?.pending))
const stashSummary = computed(() => {
  const stash = props.state.stash
  if (!stash) return ''
  const termPart = stash.term_name ? `${stash.term_name} · ` : ''
  return `${stash.class_name || '原班级'} · ${termPart}${weekRangeLabel(stash.week_start)}`
})

function submit(): void {
  if (props.state.loginPending) return
  const value = code.value
  if (value.trim() === '') return
  emit('login', value)
  code.value = ''
}
</script>

<template>
  <div class="login-page">
    <div class="login-shell">
      <section class="login-intro" aria-labelledby="login-heading">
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
          <BotanicalMark :size="40" />
          <div class="intro-brand-text">
            <span class="intro-school">教师共享周计划</span>
            <span class="intro-class">按周协作与确认</span>
          </div>
        </div>

        <h1 id="login-heading" class="intro-title">共享周计划</h1>
        <p class="intro-desc">两位搭班老师分别登录同一班级，按周查看、保存、核对并确认共享内容。</p>
        <p class="intro-desc intro-desc-secondary">只共享晨谈、集体活动和游戏安排。</p>
      </section>

      <section class="login-panel" aria-label="测试码登录">
        <header class="panel-head">
          <h2 class="panel-title">测试码登录</h2>
        </header>

        <div class="sim-banner" role="note">
          <p class="sim-banner-title">
            <BaseIcon name="info" :size="17" />
            <strong>隔离试用 · 仅使用模拟数据</strong>
          </p>
          <p class="sim-banner-hint">请粘贴或输入本轮发放的测试码，禁止填写真实信息或正式凭据。</p>
        </div>

        <div v-if="state.loginNotice" class="banner banner-warning small-banner" role="status">
          <BaseIcon name="info" :size="17" />
          <p>{{ state.loginNotice }}</p>
        </div>

        <div v-if="state.bootError" class="banner banner-error small-banner" role="alert">
          <BaseIcon name="alert" :size="17" />
          <p class="boot-error-text">
            <span>{{ state.bootError }}</span>
            <button type="button" class="text-btn small" @click="emit('retry')">
              <BaseIcon name="refresh" :size="14" />
              <span>重试连接</span>
            </button>
          </p>
        </div>

        <div v-if="state.stash" class="banner banner-warning small-banner stash-banner" role="status">
          <BaseIcon name="alert" :size="17" />
          <div class="stash-body">
            <p>
              <strong>{{ state.stash.teacher_name }}有一份{{ stashPending ? '待核实操作和未保存草稿' : '未保存的草稿' }}已保留。</strong>
              同一身份重新登录可恢复{{ stashSummary }}；换身份前请先放弃。
            </p>
            <button
              type="button"
              class="text-btn small danger stash-discard"
              :disabled="state.loginPending"
              @click="emit('discard-stash')"
            >
              <BaseIcon name="eraser" :size="14" />
              <span>放弃保留的草稿</span>
            </button>
          </div>
        </div>

        <form class="login-form" @submit.prevent="submit">
          <div class="field-row">
            <label class="field-label" for="trial-code-input">测试码 / 恢复码</label>
            <span class="field-optional">提交后自动清空</span>
          </div>
          <input
            id="trial-code-input"
            v-model="code"
            class="text-input code-input"
            type="text"
            name="trial-code"
            autocomplete="off"
            autocapitalize="off"
            autocorrect="off"
            spellcheck="false"
            placeholder="粘贴或输入测试码"
            :disabled="state.loginPending"
          />
          <button
            type="submit"
            class="btn btn-primary login-submit"
            :disabled="state.loginPending || code.trim() === ''"
          >
            <span v-if="state.loginPending" class="spinner spinner-light" aria-hidden="true"></span>
            <BaseIcon v-else name="arrow-right" :size="18" />
            <span>{{ state.loginPending ? '正在验证…' : '进入共享周计划' }}</span>
          </button>
        </form>

        <p v-if="state.loginError" class="login-error" role="alert">
          <BaseIcon name="alert" :size="16" />
          <span>{{ state.loginError }}</span>
        </p>
      </section>
    </div>
  </div>
</template>

<style scoped>
.login-page {
  position: relative;
  min-height: 100dvh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 36px var(--page-pad);
  overflow: hidden;
}

.login-shell {
  width: min(1020px, 100%);
  display: grid;
  grid-template-columns: minmax(0, 1.06fr) minmax(0, 0.94fr);
  align-items: center;
  gap: 48px;
}

.login-intro {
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

.login-intro > :not(.intro-art) {
  position: relative;
  z-index: 1;
}

.intro-brand {
  display: flex;
  align-items: center;
  gap: 11px;
  margin-bottom: 32px;
}

.intro-brand-text {
  display: flex;
  flex-direction: column;
  line-height: 1.4;
  min-width: 0;
}

.intro-school {
  font-size: 16.5px;
  font-weight: 700;
  letter-spacing: 0.04em;
  color: var(--ink);
}

.intro-class {
  font-size: 12.5px;
  color: var(--ink-muted);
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
  max-width: 430px;
  font-size: 15px;
  line-height: 1.8;
  color: var(--ink-soft);
}

.intro-desc-secondary {
  margin-top: 6px;
  font-size: 13px;
  color: var(--ink-muted);
}

.login-panel {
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

.sim-banner {
  margin-bottom: 14px;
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
  letter-spacing: 0.01em;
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

.boot-error-text {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 8px;
}

.login-form {
  display: flex;
  flex-direction: column;
}

.field-row {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 6px;
}

.field-row .field-label {
  margin-bottom: 0;
  font-size: 14px;
}

.field-row .field-optional {
  margin-left: 0;
  font-size: 11.5px;
}

.code-input {
  height: 48px;
  font-size: 16px;
  letter-spacing: 0.01em;
}

.login-submit {
  margin-top: 12px;
  width: 100%;
  min-height: 50px;
  border-radius: 15px;
  font-size: 15.5px;
}

.login-error {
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

.login-error .base-icon {
  flex: none;
  margin-top: 1px;
}

@media (max-width: 900px) {
  .login-shell {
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
  .login-page {
    align-items: flex-start;
    padding: 12px 14px calc(16px + env(safe-area-inset-bottom));
  }

  .login-shell {
    grid-template-columns: 1fr;
    gap: 10px;
  }

  .login-intro {
    padding: 2px 2px 0;
  }

  .intro-art,
  .intro-brand,
  .intro-desc-secondary {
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

  .login-panel {
    padding: 13px 14px 14px;
    border-radius: 20px;
    box-shadow: 0 12px 30px -24px rgba(32, 59, 50, 0.45);
  }

  .panel-head {
    display: none;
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

  .field-row {
    margin-bottom: 4px;
  }

  .field-row .field-label {
    font-size: 13px;
  }

  .code-input {
    height: 46px;
  }

  .login-submit {
    margin-top: 9px;
    min-height: 48px;
    border-radius: 14px;
    font-size: 15px;
  }

  .login-error {
    margin-top: 8px;
    padding: 8px 10px;
    font-size: 12px;
  }
}
</style>
