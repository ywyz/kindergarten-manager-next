<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive } from 'vue'
import { createHttpWebApi } from './api/client.ts'
import GuardDialog from './components/GuardDialog.vue'
import IdentityScreen from './components/IdentityScreen.vue'
import PlanScreen from './components/PlanScreen.vue'
import { createPlanController } from './core/controller.ts'
import { createInitialState, hasUnsavedRisk } from './core/state.ts'
import type { ViewMode } from './core/state.ts'
import type { TeacherKey } from './core/types.ts'
import { teacherName } from './core/constants.ts'

const initialMode: ViewMode =
  typeof window !== 'undefined' && window.matchMedia('(min-width: 1024px)').matches ? 'overview' : 'edit'

const state = reactive(createInitialState(initialMode))
const api = createHttpWebApi()
const controller = createPlanController({ state, api, initialMode })

const switchGuard = reactive<{ open: boolean; teacher: TeacherKey | null }>({ open: false, teacher: null })
const logoutGuard = reactive({ open: false })

function handleSelectTeacher(teacher: TeacherKey): void {
  if (state.identityPending) return
  if (state.stash && state.stash.teacher !== teacher) {
    switchGuard.teacher = teacher
    switchGuard.open = true
    return
  }
  void controller.selectTeacher(teacher)
}

function confirmSwitch(): void {
  const teacher = switchGuard.teacher
  switchGuard.open = false
  switchGuard.teacher = null
  if (!teacher) return
  controller.discardStash()
  void controller.selectTeacher(teacher)
}

function cancelSwitch(): void {
  switchGuard.open = false
  switchGuard.teacher = null
}

const switchTitle = computed(() => {
  const stash = state.stash
  return stash ? `放弃${teacherName(stash.teacher)}的未保存内容？` : '切换身份？'
})

const switchMessage = computed(() => {
  const stash = state.stash
  const target = switchGuard.teacher ? teacherName(switchGuard.teacher) : '另一位老师'
  if (!stash) return `将退出当前身份并返回身份选择，确定继续吗？`
  const content = stash.pending ? '待核实结果的操作和未保存草稿' : '未保存的草稿'
  return `${teacherName(stash.teacher)}还有一份${content}保留在本页。改为选择${target}将放弃这些内容，且无法恢复。`
})

function handleRequestLogout(): void {
  if (!state.session) return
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

const logoutTitle = computed(() => {
  if (state.pending) return '上次操作结果尚未核实，仍要退出吗？'
  if (state.conflict) return '版本冲突尚未处理，仍要退出吗？'
  return '放弃未保存的修改并退出？'
})

const logoutMessage = computed(() => {
  if (state.pending) {
    return '你刚才的保存或确认结果仍待核实，退出后将无法继续查询原操作。未保存的输入和待核实记录都会丢失。'
  }
  if (state.conflict) {
    return '对方已保存新版本，你还没有处理差异。退出后本次未保存的修改将会丢失，且无法恢复。'
  }
  return '你还有未保存的修改。退出后这些内容将丢失且无法恢复；如需保留，请先返回继续编辑并保存草稿。'
})

function onBeforeUnload(event: BeforeUnloadEvent): void {
  if (!hasUnsavedRisk(state)) return
  event.preventDefault()
  event.returnValue = ''
}

onMounted(() => {
  window.addEventListener('beforeunload', onBeforeUnload)
})

onBeforeUnmount(() => {
  window.removeEventListener('beforeunload', onBeforeUnload)
})
</script>

<template>
  <IdentityScreen v-if="!state.session" :state="state" @select="handleSelectTeacher" />
  <PlanScreen
    v-else
    :state="state"
    :controller="controller"
    @request-logout="handleRequestLogout"
  />

  <GuardDialog
    :open="switchGuard.open"
    :title="switchTitle"
    :message="switchMessage"
    confirm-label="放弃并切换"
    cancel-label="留在当前身份"
    tone="danger"
    @confirm="confirmSwitch"
    @cancel="cancelSwitch"
  />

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
</template>
