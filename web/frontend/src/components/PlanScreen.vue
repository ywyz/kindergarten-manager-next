<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import ActionBar from './ActionBar.vue'
import BaseIcon from './BaseIcon.vue'
import BotanicalMark from './BotanicalMark.vue'
import ConfirmationHistory from './ConfirmationHistory.vue'
import ConfirmDialog from './ConfirmDialog.vue'
import ConflictDialog from './ConflictDialog.vue'
import DayEditorCard from './DayEditorCard.vue'
import DayStrip from './DayStrip.vue'
import GamesEditorCard from './GamesEditorCard.vue'
import GuardDialog from './GuardDialog.vue'
import OverviewView from './OverviewView.vue'
import SnapshotViewer from './SnapshotViewer.vue'
import StatusPill from './StatusPill.vue'
import WeekQuickPreview from './WeekQuickPreview.vue'
import { CLASS_NAME, SCHOOL_NAME, TEACHERS, TERM_LABEL, WEEK_NUMBER } from '../core/constants.ts'
import type { PlanController } from '../core/controller.ts'
import { weekRangeLabel } from '../core/format.ts'
import {
  canConfirmNow,
  canEditContent,
  isDirty,
  statusInfo,
  validationIssuesFor,
  type Notice,
  type PlanState,
  type ViewMode,
} from '../core/state.ts'
import type { DayField, GameEntry, GameKey } from '../core/types.ts'

const props = defineProps<{
  state: PlanState
  controller: PlanController
}>()

const emit = defineEmits<{ (e: 'request-logout'): void }>()

const dirty = computed(() => isDirty(props.state))
const issues = computed(() => validationIssuesFor(props.state))
const canEdit = computed(() => canEditContent(props.state))
const status = computed(() => statusInfo(props.state))
const week = computed(() => props.state.week)
const draft = computed(() => props.state.draft)

const gameErrors = computed<Partial<Record<GameKey, string>>>(() => {
  const map: Partial<Record<GameKey, string>> = {}
  for (const issue of issues.value) {
    const match = /^games\.(collective_1|collective_2|free_choice_1|focus_area)\./.exec(issue.path)
    if (match) {
      const key = match[1] as GameKey
      if (!map[key]) map[key] = issue.message
    }
  }
  return map
})

const pendingBlocking = computed(() => {
  const pending = props.state.pending
  return pending && pending.phase !== 'inflight' ? pending : null
})

const schoolName = computed(() => props.state.session?.school || SCHOOL_NAME)
const className = computed(() => week.value?.class_name || props.state.session?.class_name || CLASS_NAME)
const termName = computed(() => week.value?.term_name || TERM_LABEL)
const range = computed(() => weekRangeLabel(week.value?.week_start, draft.value?.days ?? week.value?.content.days))
const teacherProfile = computed(() => TEACHERS[props.state.session?.teacher ?? 'a'])
const teacherDisplayName = computed(() => props.state.session?.name || teacherProfile.value.name)

const activeDayData = computed(() => draft.value?.days[props.state.activeDay] ?? null)
const baseDayData = computed(() => week.value?.content.days[props.state.activeDay] ?? null)

const canRefresh = computed(
  () =>
    Boolean(props.state.session) &&
    Boolean(props.state.week) &&
    !props.state.loadingWeek &&
    !props.state.refreshing &&
    !props.state.pending &&
    !props.state.conflict,
)

const confirmOpen = ref(false)
const confirmBusy = ref(false)
const discardGuardOpen = ref(false)

const NOTICE_META: Record<Notice['kind'], { cls: string; icon: string }> = {
  success: { cls: 'banner-success', icon: 'check-circle' },
  info: { cls: 'banner-info', icon: 'info' },
  warning: { cls: 'banner-warning', icon: 'alert' },
  error: { cls: 'banner-error', icon: 'alert' },
}

const noticeClass = computed(() =>
  props.state.notice ? NOTICE_META[props.state.notice.kind].cls : 'banner-info',
)
const noticeIcon = computed(() => (props.state.notice ? NOTICE_META[props.state.notice.kind].icon : 'info'))

let noticeTimer: ReturnType<typeof setTimeout> | null = null
watch(
  () => props.state.notice,
  (notice) => {
    if (noticeTimer !== null) {
      clearTimeout(noticeTimer)
      noticeTimer = null
    }
    if (notice && (notice.kind === 'success' || notice.kind === 'info')) {
      noticeTimer = setTimeout(() => {
        props.controller.dismissNotice()
        noticeTimer = null
      }, 7000)
    }
  },
)
onBeforeUnmount(() => {
  if (noticeTimer !== null) clearTimeout(noticeTimer)
})

function setMode(mode: ViewMode): void {
  props.controller.setMode(mode)
}

function onRefresh(): void {
  void props.controller.refresh()
}

function onSave(): void {
  void props.controller.save()
}

function onSelectDay(index: number): void {
  props.controller.selectDay(index)
}

function onEditDayField(field: DayField, value: string): void {
  props.controller.editDayField(props.state.activeDay, field, value)
}

function onGameName(key: GameKey, value: string): void {
  props.controller.editGameName(key, value)
}

function onGameDate(key: GameKey, date: string | null): void {
  props.controller.editGameDate(key, date)
}

function onClearGame(key: GameKey): void {
  props.controller.clearGame(key)
}

function onRestoreGame(key: GameKey, entry: GameEntry): void {
  props.controller.editGameEntry(key, entry)
}

function openDiscardGuard(): void {
  if (!dirty.value || props.state.pending || props.state.conflict || props.state.refreshing) return
  discardGuardOpen.value = true
}

function confirmDiscard(): void {
  discardGuardOpen.value = false
  props.controller.discardDraft()
}

function openConfirmDialog(): void {
  if (!canConfirmNow(props.state)) return
  confirmOpen.value = true
}

function cancelConfirm(): void {
  if (confirmBusy.value) return
  confirmOpen.value = false
}

async function submitConfirm(): Promise<void> {
  if (confirmBusy.value) return
  confirmBusy.value = true
  try {
    await props.controller.confirm()
  } finally {
    confirmBusy.value = false
    confirmOpen.value = false
  }
}

function onViewSnapshot(confirmationId: string): void {
  void props.controller.openSnapshot(confirmationId)
}

function onRetrySnapshot(confirmationId: string): void {
  void props.controller.openSnapshot(confirmationId)
}

function viewLastSnapshot(): void {
  const last = props.state.lastConfirmed
  if (last) void props.controller.openSnapshot(last.id)
}
</script>

<template>
  <div class="plan-page" :class="{ 'has-pending': Boolean(pendingBlocking) }">
    <header class="topbar">
      <div class="topbar-inner">
        <div class="brand">
          <BotanicalMark :size="34" />
          <div class="brand-text">
            <span class="brand-school">{{ schoolName }}</span>
            <span class="brand-sub">{{ className }} · 第{{ WEEK_NUMBER }}周</span>
          </div>
          <span class="sim-chip" title="本机模拟环境，请勿填写真实信息">本机模拟</span>
        </div>
        <div class="topbar-actions">
          <span v-if="state.session" class="teacher-chip" :title="`当前身份：${state.session.name}`">
            <span class="teacher-avatar-mini" :class="`tone-${teacherProfile.tone}`" aria-hidden="true">
              {{ teacherProfile.avatarChar }}
            </span>
            <span class="teacher-chip-name">{{ state.session.name }}</span>
          </span>
          <button
            v-if="week"
            type="button"
            class="icon-btn topbar-btn"
            :disabled="!canRefresh"
            :aria-label="state.refreshing ? '正在刷新' : '刷新最新版本'"
            :title="canRefresh ? '刷新最新版本' : state.refreshing ? '正在刷新' : '当前状态下暂不能刷新'"
            @click="onRefresh"
          >
            <BaseIcon name="refresh" :size="19" :class="{ spin: state.refreshing }" />
            <span class="btn-label">{{ state.refreshing ? '刷新中' : '刷新' }}</span>
          </button>
          <button
            type="button"
            class="icon-btn topbar-btn"
            aria-label="切换身份"
            title="切换身份"
            @click="emit('request-logout')"
          >
            <BaseIcon name="switch" :size="19" />
            <span class="btn-label">切换身份</span>
          </button>
        </div>
      </div>
    </header>

    <main v-if="!week" class="plan-loading">
      <div v-if="state.loadingWeek || !state.loadError" class="loading-card card">
        <span class="spinner big-spinner" aria-hidden="true"></span>
        <h1 class="loading-title">正在载入共享周计划…</h1>
        <p class="loading-sub">{{ className }} · 第 {{ WEEK_NUMBER }} 周</p>
      </div>
      <div v-else class="loading-card card" role="alert">
        <span class="loading-error-icon" aria-hidden="true"><BaseIcon name="alert" :size="26" /></span>
        <h1 class="loading-title">暂时无法载入共享周计划</h1>
        <p class="loading-error-msg">{{ state.loadError }}</p>
        <div class="loading-actions">
          <button type="button" class="btn btn-primary" @click="controller.retryLoad()">
            <BaseIcon name="refresh" :size="17" />
            <span>重新载入</span>
          </button>
          <button type="button" class="btn btn-ghost" @click="emit('request-logout')">返回身份选择</button>
        </div>
      </div>
    </main>

    <template v-else-if="draft && state.session">
      <main class="plan-main">
        <section class="week-heading" aria-labelledby="week-title">
          <p class="eyebrow">
            <BaseIcon name="leaf" :size="15" />
            <span>第 {{ WEEK_NUMBER }} 周 · {{ termName }}</span>
          </p>
          <div class="heading-row">
            <h1 id="week-title" class="week-title">共享周计划</h1>
            <div class="segmented" role="group" aria-label="切换整周查看或编辑计划">
              <button
                type="button"
                class="seg-btn"
                :class="{ 'is-active': state.mode === 'overview' }"
                :aria-pressed="state.mode === 'overview'"
                @click="setMode('overview')"
              >
                <BaseIcon name="eye" :size="16" />
                <span>整周查看</span>
              </button>
              <button
                type="button"
                class="seg-btn"
                :class="{ 'is-active': state.mode === 'edit' }"
                :aria-pressed="state.mode === 'edit'"
                @click="setMode('edit')"
              >
                <BaseIcon name="edit" :size="15" />
                <span>编辑计划</span>
              </button>
            </div>
          </div>
          <div class="heading-meta">
            <span class="meta-item">
              <BaseIcon name="users" :size="15" />
              <span>{{ className }}</span>
            </span>
            <span class="meta-dot" aria-hidden="true">·</span>
            <span class="meta-item">
              <BaseIcon name="calendar" :size="15" />
              <span>{{ range }}</span>
            </span>
            <span class="meta-teacher meta-dot" aria-hidden="true">·</span>
            <span class="meta-item meta-teacher">当前教师：{{ teacherDisplayName }}</span>
            <StatusPill :tone="status.tone" :label="status.label" />
          </div>
          <p class="sim-note">
            <BaseIcon name="info" :size="13" />
            <span>本机模拟：内容仅保存在本次模拟中，服务重启后清空；保存后搭班老师刷新可见。</span>
          </p>
        </section>

        <div v-if="state.lastConfirmed || state.notice" class="plan-banners">
          <div v-if="state.lastConfirmed" class="banner banner-success banner-action" role="status">
            <BaseIcon name="lock" :size="18" />
            <p class="banner-text">
              <strong>已确认 v{{ state.lastConfirmed.version }}</strong>
              <span>第 {{ state.lastConfirmed.confirmation_version }} 次确认的只读快照已生成，可在确认记录中回看（模拟服务重启后清空）。</span>
            </p>
            <button type="button" class="btn btn-soft btn-sm" @click="viewLastSnapshot">
              <BaseIcon name="eye" :size="15" />
              <span>查看快照</span>
            </button>
            <button
              type="button"
              class="icon-btn small"
              aria-label="关闭已确认提示"
              @click="controller.dismissLastConfirmed()"
            >
              <BaseIcon name="close" :size="16" />
            </button>
          </div>

          <div v-if="state.notice" class="banner banner-action" :class="noticeClass" role="status">
            <BaseIcon :name="noticeIcon" :size="18" />
            <p class="banner-text">{{ state.notice.message }}</p>
            <button type="button" class="icon-btn small" aria-label="关闭提示" @click="controller.dismissNotice()">
              <BaseIcon name="close" :size="16" />
            </button>
          </div>
        </div>

        <OverviewView
          v-if="state.mode === 'overview'"
          :week="week"
          :content="draft"
          :dirty="dirty"
          @edit="setMode('edit')"
          @view-snapshot="onViewSnapshot"
        />

        <div v-else class="edit-layout">
          <div class="edit-main">
            <DayStrip
              :days="draft.days"
              :base-days="week.content.days"
              :active="state.activeDay"
              :disabled="!canEdit"
              @select="onSelectDay"
            />
            <DayEditorCard
              v-if="activeDayData && baseDayData"
              :day="activeDayData"
              :base-day="baseDayData"
              :index="state.activeDay"
              :disabled="!canEdit"
              :dirty="dirty"
              @update="onEditDayField"
              @discard="openDiscardGuard"
            />
            <GamesEditorCard
              :games="draft.games"
              :disabled="!canEdit"
              :errors="gameErrors"
              @name="onGameName"
              @date="onGameDate"
              @clear="onClearGame"
              @restore="onRestoreGame"
            />
            <div class="edit-mobile-history">
              <ConfirmationHistory
                :confirmations="week.confirmations"
                :active-version="week.version"
                collapsible
                @view="onViewSnapshot"
              />
            </div>
          </div>

          <aside class="edit-aside" aria-label="整周速览与确认记录">
            <WeekQuickPreview
              :content="draft"
              :active-day="state.activeDay"
              :week-version="week.version"
              :dirty="dirty"
              @select-day="onSelectDay"
              @view-all="setMode('overview')"
            />
            <ConfirmationHistory
              :confirmations="week.confirmations"
              :active-version="week.version"
              @view="onViewSnapshot"
            />
          </aside>
        </div>
      </main>

      <ActionBar
        :state="state"
        @save="onSave"
        @confirm="openConfirmDialog"
        @reconcile="controller.reconcilePending()"
      />

      <ConfirmDialog
        v-if="confirmOpen"
        :content="draft"
        :version="week.version"
        :teacher-name="teacherDisplayName"
        :class-name="className"
        :range="range"
        :submitting="confirmBusy"
        @confirm="submitConfirm"
        @cancel="cancelConfirm"
      />

      <SnapshotViewer
        v-if="state.snapshotView"
        :view="state.snapshotView"
        @close="controller.closeSnapshot()"
        @retry="onRetrySnapshot"
      />

      <ConflictDialog
        v-if="state.conflict"
        :conflict="state.conflict"
        :base-version="week.version"
        @choose="controller.setConflictChoice"
        @choose-all="controller.setAllConflictChoices"
        @apply="controller.applyConflictResolution()"
        @take-latest="controller.takeLatest()"
        @retry="controller.retryConflictFetch()"
      />

      <GuardDialog
        :open="discardGuardOpen"
        title="放弃未保存的修改？"
        :message="`将放弃你尚未保存的全部修改，内容恢复到已保存的 v${week.version} 版本。`"
        confirm-label="放弃修改"
        cancel-label="继续编辑"
        @confirm="confirmDiscard"
        @cancel="discardGuardOpen = false"
      />
    </template>
  </div>
</template>

<style scoped>
.plan-page {
  min-height: 100dvh;
  padding-bottom: 112px;
}

.plan-page.has-pending {
  padding-bottom: 156px;
}

/* Top bar */
.topbar {
  position: sticky;
  top: 0;
  z-index: 30;
  background: rgba(250, 246, 238, 0.86);
  border-bottom: 1px solid rgba(226, 216, 199, 0.72);
  backdrop-filter: blur(14px) saturate(1.08);
  -webkit-backdrop-filter: blur(14px) saturate(1.08);
}

.topbar-inner {
  max-width: var(--page-max);
  margin: 0 auto;
  min-height: 60px;
  padding: 8px var(--page-pad);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.brand {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  flex: 1 1 auto;
}

.brand-text {
  display: flex;
  flex-direction: column;
  line-height: 1.35;
  min-width: 0;
  flex: 0 1 auto;
}

.sim-chip {
  flex: none;
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--emerald-soft);
  border: 1px solid #cbe5da;
  color: var(--emerald-deep);
  font-size: 11.5px;
  font-weight: 700;
  line-height: 1.5;
  letter-spacing: 0.02em;
  white-space: nowrap;
}

.brand-school {
  font-size: 15px;
  font-weight: 800;
  color: var(--pine);
  letter-spacing: 0.02em;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.brand-sub {
  font-size: 11.5px;
  color: var(--ink-muted);
  white-space: nowrap;
}

.topbar-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  flex: none;
}

.teacher-chip {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 3px 11px 3px 4px;
  margin-right: 4px;
  border-radius: 999px;
  background: rgba(255, 253, 248, 0.85);
  border: 1px solid var(--line);
}

.teacher-avatar-mini {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border-radius: 50%;
  background: var(--emerald);
  color: #fffdf7;
  font-size: 12.5px;
  font-weight: 800;
  flex: none;
}

.teacher-avatar-mini.tone-apricot {
  background: #f0a76d;
  color: #4b2a15;
}

.teacher-chip-name {
  font-size: 12.5px;
  font-weight: 700;
  color: var(--ink);
  white-space: nowrap;
}

.topbar-btn {
  height: 40px;
  min-width: 40px;
  padding: 0 10px;
}

/* Loading / error */
.plan-loading {
  min-height: calc(100dvh - 60px);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 32px var(--page-pad) 80px;
}

.loading-card {
  width: min(460px, 100%);
  padding: 36px 26px 32px;
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  gap: 8px;
}

.big-spinner {
  width: 30px;
  height: 30px;
  border-color: var(--emerald);
  border-right-color: transparent;
  margin-bottom: 6px;
}

.loading-title {
  font-size: 19px;
  font-weight: 800;
  color: var(--pine);
  line-height: 1.45;
}

.loading-sub {
  font-size: 13px;
  color: var(--ink-muted);
}

.loading-error-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 54px;
  height: 54px;
  border-radius: 50%;
  background: var(--danger-soft);
  color: var(--danger);
  margin-bottom: 4px;
}

.loading-error-msg {
  font-size: 13.5px;
  color: var(--ink-muted);
  line-height: 1.65;
  overflow-wrap: anywhere;
}

.loading-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 10px;
  margin-top: 12px;
}

/* Main */
.plan-main {
  max-width: var(--page-max);
  margin: 0 auto;
  padding: 22px var(--page-pad) 24px;
}

.week-heading {
  margin-bottom: 16px;
}

.heading-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  flex-wrap: wrap;
  margin-top: 4px;
}

.week-title {
  font-size: 28px;
  font-weight: 800;
  color: var(--pine);
  line-height: 1.35;
  letter-spacing: 0.01em;
}

.segmented {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 4px;
  border-radius: 14px;
  background: #ece5d6;
  border: 1px solid rgba(214, 201, 179, 0.6);
  flex: none;
}

.seg-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  min-height: 38px;
  padding: 0 14px;
  border-radius: 10px;
  font-size: 13.5px;
  font-weight: 700;
  color: var(--ink-soft);
  white-space: nowrap;
  transition: background-color 0.16s ease, color 0.16s ease, box-shadow 0.16s ease;
}

.seg-btn:hover:not(.is-active) {
  color: var(--ink);
  background: rgba(255, 253, 248, 0.55);
}

.seg-btn.is-active {
  background: var(--surface-pure);
  color: var(--pine);
  box-shadow: 0 2px 6px rgba(32, 59, 50, 0.1), 0 0 0 1px rgba(214, 201, 179, 0.35);
}

.seg-btn:focus-visible {
  outline: none;
  box-shadow: 0 0 0 2px var(--emerald);
}

.heading-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 8px;
  margin-top: 10px;
  font-size: 13px;
  color: var(--ink-soft);
}

.meta-item {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
  white-space: nowrap;
}

.meta-item .base-icon {
  color: var(--ink-muted);
}

.meta-dot {
  color: var(--ink-faint);
}

.meta-teacher {
  display: none;
}

.sim-note {
  display: flex;
  align-items: flex-start;
  gap: 5px;
  margin-top: 7px;
  font-size: 12px;
  line-height: 1.55;
  color: var(--ink-muted);
}

.sim-note .base-icon {
  margin-top: 2px;
  flex: none;
  color: var(--apricot-strong);
}

.plan-banners {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-bottom: 16px;
}

/* Edit layout */
.edit-layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 308px;
  gap: 22px;
  align-items: start;
}

.edit-main {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-width: 0;
}

.edit-aside {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-width: 0;
}

.edit-mobile-history {
  display: none;
}

@media (max-width: 1023px) {
  .edit-layout {
    grid-template-columns: 1fr;
  }

  .edit-aside {
    display: none;
  }

  .edit-mobile-history {
    display: block;
  }
}

@media (max-width: 720px) {
  .plan-page {
    padding-bottom: 132px;
  }

  .plan-page.has-pending {
    padding-bottom: 196px;
  }

  .topbar-inner {
    min-height: 56px;
    padding: 6px 14px;
    gap: 4px;
  }

  .brand {
    gap: 6px;
  }

  .brand .botanical-mark {
    width: 30px;
    height: 30px;
  }

  .brand-school {
    font-size: 14px;
  }

  .brand-sub {
    font-size: 11px;
  }

  .sim-chip {
    font-size: 10.5px;
    padding: 2px 5px;
  }

  .topbar-actions {
    gap: 2px;
  }

  .teacher-chip {
    padding: 2px 7px 2px 3px;
    margin-right: 0;
    gap: 5px;
  }

  .teacher-avatar-mini {
    width: 26px;
    height: 26px;
    font-size: 12px;
  }

  .teacher-chip-name {
    font-size: 12px;
  }

  .topbar-btn {
    height: 44px;
    min-width: 44px;
    padding: 0 8px;
  }

  .plan-main {
    padding: 16px 16px 20px;
  }

  .week-heading {
    margin-bottom: 13px;
  }

  .heading-row {
    flex-direction: column;
    align-items: stretch;
    gap: 10px;
    margin-top: 6px;
  }

  .week-title {
    font-size: 25px;
    line-height: 1.35;
  }

  .segmented {
    width: 100%;
    padding: 4px;
    border-radius: 14px;
    gap: 3px;
  }

  .seg-btn {
    flex: 1;
    min-height: 44px;
    padding: 0 10px;
    font-size: 13.5px;
    gap: 5px;
    border-radius: 10px;
  }

  .seg-btn .base-icon {
    width: 16px;
    height: 16px;
  }

  .heading-meta {
    margin-top: 9px;
    font-size: 12.5px;
    gap: 5px 7px;
  }

  .sim-note {
    margin-top: 5px;
    font-size: 11.5px;
    line-height: 1.55;
  }

  .plan-banners {
    margin-bottom: 13px;
  }

  .plan-banners .banner-action {
    flex-wrap: wrap;
    row-gap: 8px;
  }

  .plan-banners .banner-action .banner-text {
    flex-basis: calc(100% - 44px);
  }

  .plan-banners .banner-action .btn {
    margin-left: 26px;
  }

  .edit-main {
    gap: 12px;
  }
}

@media (max-width: 384px) {
  .teacher-chip {
    display: none;
  }

  .meta-teacher {
    display: inline-flex;
  }

  .meta-dot.meta-teacher {
    display: inline;
  }
}

@media (max-width: 360px) {
  .topbar-inner {
    padding: 6px 12px;
  }

  .brand .botanical-mark {
    width: 28px;
    height: 28px;
  }

  .brand-school {
    font-size: 13px;
  }

  .sim-chip {
    font-size: 10px;
    padding: 2px 4px;
  }

  .brand-sub {
    display: none;
  }
}
</style>
