<script setup lang="ts">
import type { PlanState } from '../core/state.ts'
import BaseIcon from './BaseIcon.vue'
import BotanicalMark from './BotanicalMark.vue'

defineProps<{
  status: Exclude<PlanState['logoutState'], 'idle'>
  error: string | null
}>()

const emit = defineEmits<{ (e: 'retry'): void }>()
</script>

<template>
  <div class="logout-page">
    <div v-if="status === 'pending'" class="logout-card card" role="status" aria-live="polite">
      <BotanicalMark :size="46" />
      <span class="spinner logout-spinner" aria-hidden="true"></span>
      <h1 class="logout-title">正在退出登录…</h1>
      <p class="logout-desc">正在确认注销本机会话，请稍候。确认完成前暂时不能重新登录。</p>
    </div>

    <div v-else class="logout-card card" role="alert">
      <span class="logout-warning-icon" aria-hidden="true"><BaseIcon name="alert" :size="26" /></span>
      <h1 class="logout-title">退出尚未确认</h1>
      <p class="logout-strong">本机可能仍处于登录状态</p>
      <p class="logout-desc">
        注销请求没有成功完成{{ error ? `（${error}）` : '' }}。请检查网络后重试退出；确认成功前请不要重新登录，也不要让其他人使用本页。
      </p>
      <button type="button" class="btn btn-primary logout-retry" @click="emit('retry')">
        <BaseIcon name="refresh" :size="18" />
        <span>重试退出</span>
      </button>
    </div>
  </div>
</template>

<style scoped>
.logout-page {
  min-height: 100dvh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px var(--page-pad);
}

.logout-card {
  width: min(440px, 100%);
  padding: 32px 26px 28px;
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  gap: 8px;
}

.logout-spinner {
  width: 28px;
  height: 28px;
  border-color: var(--emerald);
  border-right-color: transparent;
  margin-top: 6px;
}

.logout-warning-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 54px;
  height: 54px;
  border-radius: 50%;
  background: var(--amber-soft);
  color: var(--amber);
}

.logout-title {
  margin-top: 4px;
  font-size: 20px;
  font-weight: 800;
  color: var(--pine);
  line-height: 1.45;
}

.logout-strong {
  font-size: 14.5px;
  font-weight: 800;
  color: var(--amber);
  line-height: 1.5;
}

.logout-desc {
  font-size: 13.5px;
  line-height: 1.7;
  color: var(--ink-soft);
  overflow-wrap: anywhere;
}

.logout-retry {
  margin-top: 10px;
  width: 100%;
  min-height: 50px;
  border-radius: 15px;
  font-size: 15.5px;
}

@media (max-width: 720px) {
  .logout-card {
    padding: 26px 18px 20px;
    border-radius: 22px;
  }

  .logout-title {
    font-size: 19px;
  }
}
</style>
