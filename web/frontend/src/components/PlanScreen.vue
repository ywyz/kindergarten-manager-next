<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { clampWeekToTerm, localTodayIso, mondayOf, termWeekStarts } from '../core/calendar.ts'
import { ISOLATION_LABEL } from '../core/constants.ts'
import { weekRangeLabel } from '../core/format.ts'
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
import type { PlanController } from '../core/controller.ts'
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
const context = computed(() => props.state.context)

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

const schoolName = computed(() => context.value?.school ?? '')
const teacherName = computed(() => context.value?.name ?? '')
const teacherInitial = computed(() => teacherName.value.trim().charAt(0) || '师')

const termOptions = computed(() => {
  const terms = context.value?.terms ?? []
  return terms
    .map((term) => ({ term, weeks: termWeekStarts(term) }))
    .filter((entry) => entry.weeks.length > 0)
})
const hasAvailableWeeks = computed(() => termOptions.value.length > 0)
const selectedTermEntry = computed(
  () => termOptions.value.find((entry) => entry.term.term_id === props.state.selectedTermId) ?? null,
)
const weekOptions = computed(() => {
  const entry = selectedTermEntry.value
  if (!entry) return []
  return entry.weeks.map((value, index) => ({
    value,
    weekNumber: index + 1,
    label: `第${index + 1}周`,
  }))
})
const selectedWeekIndex = computed(() =>
  weekOptions.value.findIndex((option) => option.value === props.state.selectedWeekStart),
)

const className = computed(() => week.value?.class_name || context.value?.class_name || '')
const termName = computed(() => week.value?.term_name || selectedTermEntry.value?.term.name || '')
const activeWeekStart = computed(() => week.value?.week_start ?? props.state.selectedWeekStart ?? '')
const weekNumber = computed(() => {
  const entry = selectedTermEntry.value
  const start = activeWeekStart.value
  if (!entry || !start) return null
  const index = entry.weeks.indexOf(start)
  return index >= 0 ? index + 1 : null
})
const range = computed(() => (activeWeekStart.value ? weekRangeLabel(activeWeekStart.value) : ''))

const activeDayData = computed(() => draft.value?.days[props.state.activeDay] ?? null)
const baseDayData = computed(() => week.value?.content.days[props.state.activeDay] ?? null)

const switchLocked = computed(
  () => props.state.loadingWeek || props.state.refreshing || Boolean(props.state.pending),
)
const canSwitchTerm = computed(() => !switchLocked.value && termOptions.value.length > 1)
const canPrevWeek = computed(() => !switchLocked.value && selectedWeekIndex.value > 0)
const canNextWeek = computed(
  () =>
    !switchLocked.value &&
    selectedWeekIndex.value >= 0 &&
    selectedWeekIndex.value < weekOptions.value.length - 1,
)

const canRefresh = computed(
  () =>
    Boolean(props.state.context) &&
    Boolean(props.state.week) &&
    !props.state.loadingWeek &&
    !props.state.refreshing &&
    !props.state.pending &&
    !props.state.conflict,
)

const confirmOpen = ref(false)
const confirmBusy = ref(false)
const discardGuardOpen = ref(false)
const switchGuard = reactive<{ open: boolean; termId: string; weekStart: string }>({
  open: false,
  termId: '',
  weekStart: '',
})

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

function defaultWeekForTerm(termId: string): string | null {
  const entry = termOptions.value.find((item) => item.term.term_id === termId)
  if (!entry) return null
  return clampWeekToTerm(entry.term, mondayOf(localTodayIso()))
}

function requestTargetChange(termId: string, weekStart: string | null): 'started' | 'guarded' | 'ignored' {
  if (!termId || !weekStart) return 'ignored'
  if (termId === props.state.selectedTermId && weekStart === props.state.selectedWeekStart && week.value) {
    return 'ignored'
  }
  if (switchLocked.value) return 'ignored'
  if (dirty.value || props.state.conflict) {
    switchGuard.termId = termId
    switchGuard.weekStart = weekStart
    switchGuard.open = true
    return 'guarded'
  }
  void props.controller.switchTarget(termId, weekStart)
  return 'started'
}

function onTermSelect(event: Event): void {
  const el = event.target as HTMLSelectElement | null
  if (!el) return
  const termId = el.value
  const weekStart = defaultWeekForTerm(termId)
  const result = weekStart ? requestTargetChange(termId, weekStart) : 'ignored'
  if (result !== 'started') el.value = props.state.selectedTermId ?? ''
}

function onWeekSelect(event: Event): void {
  const el = event.target as HTMLSelectElement | null
  if (!el) return
  const weekStart = el.value
  const termId = props.state.selectedTermId ?? ''
  const result = requestTargetChange(termId, weekStart)
  if (result !== 'started') el.value = props.state.selectedWeekStart ?? ''
}

function stepWeek(delta: number): void {
  const index = selectedWeekIndex.value
  if (index < 0) return
  const next = weekOptions.value[index + delta]
  if (!next || !props.state.selectedTermId) return
  requestTargetChange(props.state.selectedTermId, next.value)
}

const switchTargetLabel = computed(() => {
  const term = context.value?.terms.find((item) => item.term_id === switchGuard.termId)
  const weekStart = switchGuard.weekStart
  const weekLabel = weekStart ? weekRangeLabel(weekStart) : ''
  let numberLabel = '所选周次'
  if (term && weekStart) {
    const index = termWeekStarts(term).indexOf(weekStart)
    if (index >= 0) numberLabel = `第${index + 1}周`
  }
  const termLabel = term?.name ?? '所选学期'
  return weekLabel ? `${termLabel} · ${numberLabel}（${weekLabel}）` : termLabel
})

const switchMessage = computed(() => {
  if (props.state.conflict) {
    return `当前有尚未处理的版本差异。切换到「${switchTargetLabel.value}」将放弃本页草稿和待处理差异，且无法恢复。`
  }
  return `你还有未保存的修改。切换到「${switchTargetLabel.value}」将放弃这些内容，且无法恢复。`
})

function confirmTargetSwitch(): void {
  const termId = switchGuard.termId
  const weekStart = switchGuard.weekStart
  switchGuard.open = false
  switchGuard.termId = ''
  switchGuard.weekStart = ''
  if (!termId || !weekStart) return
  void props.controller.switchTarget(termId, weekStart, { discardDraft: true })
}

function cancelTargetSwitch(): void {
  switchGuard.open = false
  switchGuard.termId = ''
  switchGuard.weekStart = ''
}

function openDiscardGuard(): void {
  if (!dirty.value || props.state.pending || props.state.conflict || props.state.refreshing) return
  discardGuardOpen.value = true
}

function confirmDiscard(): void {
  discardGuardOpen.value = false
  props.controller.discardDraft()
}

const discardMessage = computed(() => {
  const version = week.value?.version ?? 0
  return version > 0
    ? `将放弃你尚未保存的全部修改，内容恢复到已保存的 v${version} 版本。`
    : '将放弃你尚未保存的全部修改，内容恢复为空白周。'
})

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
            <span class="brand-sub">{{ className }} · {{ teacherName }}</span>
          </div>
          <span class="sim-chip" :title="ISOLATION_LABEL">隔离试用</span>
        </div>
        <div class="topbar-actions">
          <span v-if="state.context" class="teacher-chip" :title="`当前教师：${teacherName}`">
            <span class="teacher-avatar-mini" aria-hidden="true">{{ teacherInitial }}</span>
            <span class="teacher-chip-name">{{ teacherName }}</span>
          </span>
          <button
            type="button"
            class="icon-btn topbar-btn"
            :disabled="!canRefresh"
            :aria-label="state.refreshing ? '正在刷新' : '主动刷新最新版本'"
            :title="
              canRefresh
                ? '主动刷新获取搭班老师最新保存内容（无实时推送）'
                : state.refreshing
                  ? '正在刷新'
                  : '当前状态下暂不能刷新'
            "
            @click="onRefresh"
          >
            <BaseIcon name="refresh" :size="19" :class="{ spin: state.refreshing }" />
            <span class="btn-label">{{ state.refreshing ? '刷新中' : '刷新' }}</span>
          </button>
          <button
            type="button"
            class="icon-btn topbar-btn"
            aria-label="退出登录"
            title="退出登录"
            @click="emit('request-logout')"
          >
            <BaseIcon name="switch" :size="19" />
            <span class="btn-label">退出</span>
          </button>
        </div>
      </div>
    </header>

    <main v-if="!hasAvailableWeeks" class="plan-loading">
      <div class="loading-card card" role="status">
        <span class="loading-error-icon info" aria-hidden="true"><BaseIcon name="info" :size="26" /></span>
        <h1 class="loading-title">当前班级暂无可用的完整工作周</h1>
        <p class="loading-error-msg">服务未返回包含完整周一至周五的学期周次，请联系部署方确认合成学期与班级信息。</p>
        <div class="loading-actions">
          <button type="button" class="btn btn-ghost" @click="emit('request-logout')">退出登录</button>
        </div>
      </div>
    </main>

    <main v-else class="plan-main">
      <section class="week-heading" aria-labelledby="week-title">
        <p class="eyebrow">
          <BaseIcon name="leaf" :size="15" />
          <span>
            <template v-if="weekNumber">第 {{ weekNumber }} 周 · </template>{{ termName }}
          </span>
        </p>
        <div class="heading-row">
          <h1 id="week-title" class="week-title">共享周计划</h1>
          <div
            v-if="week && draft"
            class="segmented"
            role="group"
            aria-label="切换整周查看或编辑计划"
          >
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

        <div class="week-controls" role="group" aria-label="选择学期和周次">
          <label class="control-field">
            <span class="control-label">学期</span>
            <div class="select-wrap">
              <select
                class="select-input control-select"
                :value="state.selectedTermId ?? ''"
                :disabled="!canSwitchTerm"
                aria-label="选择学期"
                @change="onTermSelect"
              >
                <option v-for="opt in termOptions" :key="opt.term.term_id" :value="opt.term.term_id">
                  {{ opt.term.name }}
                </option>
              </select>
              <BaseIcon name="calendar" :size="16" class="select-icon" />
              <BaseIcon name="chevron-down" :size="16" class="select-chevron" />
            </div>
          </label>

          <label class="control-field control-week">
            <span class="control-label">周次</span>
            <div class="week-stepper">
              <button
                type="button"
                class="icon-btn step-btn"
                :disabled="!canPrevWeek"
                aria-label="上一周"
                title="上一周"
                @click="stepWeek(-1)"
              >
                <BaseIcon name="chevron-left" :size="18" />
              </button>
              <div class="select-wrap week-select-wrap">
                <select
                  class="select-input control-select week-select"
                  :value="state.selectedWeekStart ?? ''"
                  :disabled="switchLocked || weekOptions.length <= 1"
                  aria-label="选择周次"
                  @change="onWeekSelect"
                >
                  <option v-for="opt in weekOptions" :key="opt.value" :value="opt.value">
                    {{ opt.label }}
                  </option>
                </select>
                <BaseIcon name="calendar" :size="16" class="select-icon" />
                <BaseIcon name="chevron-down" :size="16" class="select-chevron" />
              </div>
              <button
                type="button"
                class="icon-btn step-btn"
                :disabled="!canNextWeek"
                aria-label="下一周"
                title="下一周"
                @click="stepWeek(1)"
              >
                <BaseIcon name="chevron-right" :size="18" />
              </button>
            </div>
          </label>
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
          <span class="meta-dot meta-teacher" aria-hidden="true">·</span>
          <span class="meta-item meta-teacher">教师：{{ teacherName }}</span>
          <StatusPill :tone="status.tone" :label="status.label" />
        </div>
        <p class="sim-note">
          <BaseIcon name="info" :size="13" />
          <span>
            <strong>隔离试用 · 仅使用模拟数据，请勿填写真实信息。</strong>
            保存后搭班老师需主动刷新（无实时推送）。
          </span>
        </p>
      </section>

      <div class="plan-body">
        <div v-if="!week" class="week-state-wrap">
          <div v-if="state.loadingWeek" class="loading-card card" role="status">
            <span class="spinner big-spinner" aria-hidden="true"></span>
            <h1 class="loading-title">正在载入共享周计划…</h1>
            <p class="loading-sub">
              {{ className }} · {{ termName }}<template v-if="weekNumber"> · 第 {{ weekNumber }} 周</template>
            </p>
          </div>
          <div v-else class="loading-card card" role="alert">
            <span class="loading-error-icon" aria-hidden="true"><BaseIcon name="alert" :size="26" /></span>
            <h1 class="loading-title">暂时无法载入共享周计划</h1>
            <p class="loading-error-msg">{{ state.loadError || '请稍后重试。' }}</p>
            <div class="loading-actions">
              <button type="button" class="btn btn-primary" @click="controller.retryLoad()">
                <BaseIcon name="refresh" :size="17" />
                <span>重新载入</span>
              </button>
              <button type="button" class="btn btn-ghost" @click="emit('request-logout')">退出登录</button>
            </div>
          </div>
        </div>

        <template v-else-if="draft && state.context">
          <div v-if="state.lastConfirmed || state.notice" class="plan-banners">
            <div v-if="state.lastConfirmed" class="banner banner-success banner-action" role="status">
              <BaseIcon name="lock" :size="18" />
              <p class="banner-text">
                <strong>已确认 v{{ state.lastConfirmed.version }}</strong>
                <span>第 {{ state.lastConfirmed.confirmation_version }} 次确认的只读快照已生成，可在确认记录中回看。</span>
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
                :week-start="week.week_start"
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
        </template>
      </div>
    </main>

    <ActionBar
      v-if="week && draft"
      :state="state"
      @save="onSave"
      @confirm="openConfirmDialog"
      @reconcile="controller.reconcilePending()"
    />

    <ConfirmDialog
      v-if="confirmOpen && week && draft"
      :content="draft"
      :version="week.version"
      :teacher-name="teacherName"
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
      v-if="state.conflict && week"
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
      :message="discardMessage"
      confirm-label="放弃修改"
      cancel-label="继续编辑"
      @confirm="confirmDiscard"
      @cancel="discardGuardOpen = false"
    />

    <GuardDialog
      :open="switchGuard.open"
      title="切换学期或周次并放弃当前修改？"
      :message="switchMessage"
      confirm-label="放弃并切换"
      cancel-label="留在当前周"
      tone="danger"
      @confirm="confirmTargetSwitch"
      @cancel="cancelTargetSwitch"
    />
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
  background: var(--apricot-soft);
  border: 1px solid #efd5be;
  color: var(--apricot-ink);
  font-size: 11.5px;
  font-weight: 800;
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
  overflow: hidden;
  text-overflow: ellipsis;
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

.week-state-wrap {
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 36px 0 64px;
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

.loading-error-icon.info {
  background: var(--amber-soft);
  color: var(--amber);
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

/* Term / week selector */
.week-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 10px 14px;
  margin-top: 14px;
}

.control-field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
  flex: 1 1 230px;
}

.control-week {
  flex: 1.45 1 340px;
}

.control-label {
  font-size: 12px;
  font-weight: 700;
  color: var(--ink-muted);
  line-height: 1.4;
}

.control-select {
  height: 44px;
  font-size: 14px;
  padding-left: 36px;
  padding-right: 32px;
  background-color: var(--surface-pure);
  font-weight: 600;
}

.week-stepper {
  display: flex;
  align-items: stretch;
  gap: 6px;
  min-width: 0;
}

.week-stepper .step-btn {
  flex: none;
  width: 44px;
  height: 44px;
  min-width: 44px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--surface-pure);
  color: var(--ink-soft);
}

.week-stepper .step-btn:hover:not(:disabled) {
  border-color: var(--line-strong);
  background: var(--surface-tint);
  color: var(--ink);
}

.week-select-wrap {
  flex: 1;
  min-width: 0;
}

.week-select {
  padding-left: 36px;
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

.sim-note strong {
  color: var(--apricot-ink);
  font-weight: 700;
}

.sim-note .base-icon {
  margin-top: 2px;
  flex: none;
  color: var(--apricot-strong);
}

.plan-body {
  min-height: 220px;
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
    padding: 2px 6px;
  }

  .teacher-chip {
    display: none;
  }

  .meta-teacher {
    display: inline-flex;
  }

  .meta-dot.meta-teacher {
    display: inline;
  }

  .topbar-actions {
    gap: 2px;
  }

  .topbar-btn {
    height: 44px;
    min-width: 44px;
    padding: 0 8px;
  }

  .plan-main {
    padding: 10px 14px 20px;
  }

  .week-heading {
    margin-bottom: 8px;
  }

  .eyebrow {
    font-size: 11.5px;
    line-height: 1.4;
  }

  .heading-row {
    flex-direction: row;
    flex-wrap: nowrap;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
    margin-top: 2px;
  }

  .week-title {
    flex: 1 1 auto;
    min-width: 0;
    font-size: 20px;
    line-height: 1.35;
    letter-spacing: 0;
    white-space: nowrap;
  }

  .segmented {
    flex: 0 0 auto;
    width: auto;
    padding: 3px;
    border-radius: 12px;
    gap: 2px;
  }

  .seg-btn {
    flex: none;
    min-height: 44px;
    padding: 0 6px;
    font-size: 12.5px;
    gap: 3px;
    border-radius: 8px;
  }

  .seg-btn .base-icon {
    width: 15px;
    height: 15px;
  }

  .week-controls {
    flex-direction: column;
    align-items: stretch;
    gap: 5px;
    margin-top: 6px;
  }

  .control-field,
  .control-week {
    flex: 1 1 auto;
  }

  .control-label {
    display: none;
  }

  .control-select {
    height: 46px;
    font-size: 16px;
  }

  .week-stepper .step-btn {
    width: 46px;
    height: 46px;
  }

  .heading-meta {
    margin-top: 6px;
    font-size: 12px;
    line-height: 1.45;
    gap: 4px 6px;
  }

  .sim-note {
    margin-top: 4px;
    font-size: 11.5px;
    line-height: 1.5;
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

  .week-state-wrap {
    padding: 20px 0 48px;
  }
}

@media (max-width: 384px) {
  .sim-chip {
    font-size: 10px;
    padding: 2px 5px;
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

  .brand-sub {
    display: none;
  }
}
</style>
