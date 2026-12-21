<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive } from 'vue'
import { createHttpWebApi } from './api/client.ts'
import BaseIcon from './components/BaseIcon.vue'
import ClassBindingScreen from './components/ClassBindingScreen.vue'
import GuardDialog from './components/GuardDialog.vue'
import LoginScreen from './components/LoginScreen.vue'
import LogoutScreen from './components/LogoutScreen.vue'
import PlanScreen from './components/PlanScreen.vue'
import BotanicalMark from './components/BotanicalMark.vue'
import { createPlanController } from './core/controller.ts'
import { weekRangeLabel } from './core/format.ts'
import { createInitialState, hasUnsavedRisk } from './core/state.ts'
import type { ViewMode } from './core/state.ts'

const initialMode: ViewMode =
  typeof window !== 'undefined' && window.matchMedia('(min-width: 1024px)').matches ? 'overview' : 'edit'

const state = reactive(createInitialState(initialMode))
const api = createHttpWebApi()
const controller = createPlanController({ state, api, initialMode })

void controller.bootstrap()

const logoutGuard = reactive({ open: false })
const stashGuard = reactive({ open: false })

function handleLogin(code: string): void {
  void controller.login(code)
}

function handleRetryBootstrap(): void {
  void controller.retryBootstrap()
}

function handleSelectClass(classId: string): void {
  void controller.selectClass(classId)
}

function handleRequestLogout(): void {
  if (!state.context) return
  if (hasUnsavedRisk(state)) {
    logoutGuard.open = true
    return
  }
  void controller.logout()
}

async function confirmLogout(): Promise<void> {
  logoutGuard.open = false
  await controller.logout(true)
}

function cancelLogout(): void {
  logoutGuard.open = false
}

function handleRetryLogout(): void {
  void controller.retryLogout()
}

function handleRetryRevalidate(): void {
  void controller.retryRevalidate()
}

function onPageShow(event: PageTransitionEvent): void {
  if (event.persisted) void controller.revalidateSession()
}

function handleRequestDiscardStash(): void {
  if (!state.stash) return
  stashGuard.open = true
}

function confirmDiscardStash(): void {
  stashGuard.open = false
  controller.discardStash()
}

function cancelDiscardStash(): void {
  stashGuard.open = false
}

const logoutTitle = computed(() => {
  if (state.pending) return '上次操作结果尚未核实，仍要退出吗？'
  if (state.conflict) return '版本冲突尚未处理，仍要退出吗？'
  if (state.stash) return '放弃保留的未保存草稿并退出？'
  return '放弃未保存的修改并退出？'
})

const logoutMessage = computed(() => {
  if (state.pending) {
    return '你刚才的保存或确认结果仍待核实，退出后将无法继续查询原操作。未保存的输入和待核实记录都会丢失，且无法恢复。'
  }
  if (state.conflict) {
    return '当前有尚未处理的版本差异。退出后本页未保存的修改将会丢失，且无法恢复。'
  }
  if (state.stash) {
    return '返回登录页后将放弃保留在本页的未保存草稿和待核实记录，且无法恢复。'
  }
  return '你还有未保存的修改。退出后这些内容将丢失且无法恢复；如需保留，请先返回继续编辑并保存草稿。'
})

const stashMessage = computed(() => {
  const stash = state.stash
  if (!stash) return ''
  const pending = stash.pending ? '待核实结果的操作和' : ''
  return `将放弃${stash.teacher_name}保留在本页的${pending}未保存草稿（${stash.class_name} · ${stash.term_name} · ${weekRangeLabel(stash.week_start)}），且无法恢复。`
})

function onBeforeUnload(event: BeforeUnloadEvent): void {
  if (!hasUnsavedRisk(state)) return
  event.preventDefault()
  event.returnValue = ''
}

onMounted(() => {
  window.addEventListener('beforeunload', onBeforeUnload)
  window.addEventListener('pageshow', onPageShow)
})

onBeforeUnmount(() => {
  window.removeEventListener('beforeunload', onBeforeUnload)
  window.removeEventListener('pageshow', onPageShow)
})
</script>

<template>
  <div v-if="state.bootstrapping || state.revalidating" class="boot-screen" role="status">
    <div class="boot-card card">
      <BotanicalMark :size="46" />
      <span class="spinner boot-spinner" aria-hidden="true"></span>
      <h1 class="boot-title">{{ state.revalidating ? '正在核实登录状态…' : '正在确认登录状态…' }}</h1>
      <p class="boot-sub">隔离试用 · 仅使用模拟数据</p>
    </div>
  </div>

  <div v-else-if="state.revalidateError" class="boot-screen" role="alert">
    <div class="boot-card card">
      <span class="boot-error-icon" aria-hidden="true"><BaseIcon name="alert" :size="26" /></span>
      <h1 class="boot-title">暂时无法确认登录状态</h1>
      <p class="boot-error-msg">{{ state.revalidateError }}</p>
      <p class="boot-sub">为保护当前内容，页面已暂时隐藏。请检查网络后重试。</p>
      <button type="button" class="btn btn-primary boot-retry" @click="handleRetryRevalidate">
        <BaseIcon name="refresh" :size="17" />
        <span>重试</span>
      </button>
    </div>
  </div>

  <LogoutScreen
    v-else-if="state.logoutState !== 'idle'"
    :status="state.logoutState"
    :error="state.logoutError"
    @retry="handleRetryLogout"
  />

  <LoginScreen
    v-else-if="!state.context"
    :state="state"
    @login="handleLogin"
    @retry="handleRetryBootstrap"
    @discard-stash="handleRequestDiscardStash"
  />

  <ClassBindingScreen
    v-else-if="state.context.class_id === null"
    :state="state"
    @select="handleSelectClass"
    @logout="handleRequestLogout"
    @discard-stash="handleRequestDiscardStash"
  />

  <PlanScreen v-else :state="state" :controller="controller" @request-logout="handleRequestLogout" />

  <GuardDialog
    :open="logoutGuard.open"
    :title="logoutTitle"
    :message="logoutMessage"
    confirm-label="放弃并退出"
    cancel-label="继续编辑"
    tone="danger"
    @confirm="confirmLogout"
    @cancel="cancelLogout"
  />

  <GuardDialog
    :open="stashGuard.open"
    title="放弃保留的草稿？"
    :message="stashMessage"
    confirm-label="放弃草稿"
    cancel-label="保留"
    tone="danger"
    @confirm="confirmDiscardStash"
    @cancel="cancelDiscardStash"
  />
</template>

<style scoped>
.boot-screen {
  min-height: 100dvh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 32px var(--page-pad);
}

.boot-card {
  width: min(420px, 100%);
  padding: 34px 26px 30px;
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  gap: 10px;
}

.boot-spinner {
  width: 26px;
  height: 26px;
  border-color: var(--emerald);
  border-right-color: transparent;
  margin-top: 6px;
}

.boot-title {
  font-size: 19px;
  font-weight: 800;
  color: var(--pine);
  line-height: 1.45;
}

.boot-sub {
  font-size: 12.5px;
  color: var(--ink-muted);
  line-height: 1.6;
}

.boot-error-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 54px;
  height: 54px;
  border-radius: 50%;
  background: var(--danger-soft);
  color: var(--danger);
}

.boot-error-msg {
  font-size: 13.5px;
  color: var(--ink-soft);
  line-height: 1.65;
  overflow-wrap: anywhere;
}

.boot-retry {
  margin-top: 8px;
  min-width: 150px;
  min-height: 46px;
}
</style>
