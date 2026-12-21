<script setup lang="ts">
import { computed } from 'vue'
import {
  actionHint,
  canConfirmNow,
  canSaveNow,
  isDirty,
  isVersionConfirmed,
  statusInfo,
  validationIssuesFor,
  type PlanState,
} from '../core/state.ts'
import BaseIcon from './BaseIcon.vue'

const props = defineProps<{ state: PlanState }>()

defineEmits<{ (e: 'save'): void; (e: 'confirm'): void; (e: 'reconcile'): void }>()

const dirty = computed(() => isDirty(props.state))
const status = computed(() => statusInfo(props.state))
const hint = computed(() => actionHint(props.state))
const issues = computed(() => validationIssuesFor(props.state))
const saveEnabled = computed(() => canSaveNow(props.state) && issues.value.length === 0)
const confirmEnabled = computed(() => canConfirmNow(props.state))
const saving = computed(
  () => props.state.pending?.kind === 'save' && props.state.pending.phase === 'inflight',
)
const confirming = computed(
  () => props.state.pending?.kind === 'confirm' && props.state.pending.phase === 'inflight',
)
const confirmedCurrent = computed(
  () => Boolean(props.state.week) && isVersionConfirmed(props.state.week, props.state.week!.version),
)
const notSavedYet = computed(
  () => !dirty.value && Boolean(props.state.week) && props.state.week!.version <= 0,
)
const pendingBlocking = computed(() => {
  const pending = props.state.pending
  return pending && pending.phase !== 'inflight' ? pending : null
})
const saveLabel = computed(() =>
  saving.value ? '保存中…' : dirty.value ? '保存草稿' : notSavedYet.value ? '尚未保存' : '已保存',
)
const confirmLabel = computed(() => (confirming.value ? '确认中…' : confirmedCurrent.value ? '已确认' : '确认本周'))
</script>

<template>
  <footer class="action-bar" aria-label="保存与确认操作">
    <div v-if="pendingBlocking" class="action-pending" role="status">
      <BaseIcon name="alert" :size="18" />
      <p class="action-pending-text">
        <strong>{{ pendingBlocking.kind === 'save' ? '保存' : '确认' }}结果待核实</strong>
        <span>
          输入和原请求编号已保留，不会重复提交。{{ pendingBlocking.error ? `（${pendingBlocking.error}）` : '' }}
        </span>
      </p>
      <button
        type="button"
        class="btn btn-warning-soft btn-sm action-pending-btn"
        :disabled="pendingBlocking.phase === 'reconciling'"
        @click="$emit('reconcile')"
      >
        <span v-if="pendingBlocking.phase === 'reconciling'" class="spinner" aria-hidden="true"></span>
        <BaseIcon v-else name="refresh" :size="15" />
        <span>{{ pendingBlocking.phase === 'reconciling' ? '正在核实…' : '重新查询结果' }}</span>
      </button>
    </div>

    <div class="action-bar-inner">
      <div class="action-info">
        <div class="action-status-row">
          <span class="action-dot" :class="`tone-${status.tone}`" aria-hidden="true"></span>
          <span class="action-status-label">{{ status.label }}</span>
        </div>
        <p class="action-hint">{{ hint }}</p>
      </div>

      <div class="action-buttons">
        <button type="button" class="btn btn-save" :disabled="!saveEnabled" @click="$emit('save')">
          <span v-if="saving" class="spinner spinner-light" aria-hidden="true"></span>
          <BaseIcon v-else :name="dirty ? 'save' : 'check'" :size="19" />
          <span>{{ saveLabel }}</span>
        </button>
        <button type="button" class="btn btn-confirm" :disabled="!confirmEnabled" @click="$emit('confirm')">
          <span v-if="confirming" class="spinner spinner-light" aria-hidden="true"></span>
          <BaseIcon v-else :name="confirmedCurrent ? 'check-circle' : 'lock'" :size="19" />
          <span>{{ confirmLabel }}</span>
        </button>
      </div>
    </div>
  </footer>
</template>

<style scoped>
.action-bar {
  position: fixed;
  left: 0;
  right: 0;
  bottom: 0;
  z-index: 40;
  background: rgba(255, 252, 245, 0.93);
  border-top: 1px solid rgba(216, 204, 181, 0.85);
  box-shadow: 0 -16px 36px -26px rgba(32, 59, 50, 0.35);
  backdrop-filter: blur(14px) saturate(1.1);
  -webkit-backdrop-filter: blur(14px) saturate(1.1);
  padding-bottom: env(safe-area-inset-bottom);
}

.action-pending {
  display: flex;
  align-items: center;
  gap: 10px;
  max-width: var(--page-max);
  margin: 0 auto;
  padding: 9px var(--bar-pad) 0;
  color: #72490b;
}

.action-pending > .base-icon {
  flex: none;
}

.action-pending-text {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 2px 8px;
  font-size: 12.5px;
  line-height: 1.55;
}

.action-pending-text strong {
  font-weight: 800;
  color: #5f3c08;
}

.action-pending-text span {
  overflow-wrap: anywhere;
}

.action-pending-btn {
  flex: none;
  background: #fff8e8;
}

.action-bar-inner {
  max-width: var(--page-max);
  margin: 0 auto;
  padding: 11px var(--bar-pad);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 18px;
}

.action-info {
  min-width: 0;
  flex: 1;
}

.action-status-row {
  display: flex;
  align-items: center;
  gap: 7px;
}

.action-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--ink-muted);
  flex: none;
}

.action-dot.tone-emerald {
  background: var(--emerald);
}

.action-dot.tone-apricot {
  background: var(--apricot);
}

.action-dot.tone-amber {
  background: #cf8a1f;
}

.action-dot.tone-danger {
  background: var(--danger);
}

.action-dot.tone-working {
  background: var(--emerald);
  animation: pulseDot 1.1s ease-in-out infinite;
}

.action-status-label {
  font-size: 13.5px;
  font-weight: 800;
  color: var(--ink);
  letter-spacing: 0.01em;
  white-space: nowrap;
}

.action-hint {
  margin-top: 2px;
  font-size: 12.5px;
  color: var(--ink-muted);
  line-height: 1.5;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.action-buttons {
  display: flex;
  align-items: center;
  gap: 10px;
  flex: none;
}

.action-buttons .btn {
  min-width: 146px;
  min-height: 48px;
  padding: 0 22px;
  border-radius: 15px;
  font-size: 15.5px;
}

.btn-save {
  background: linear-gradient(180deg, #1e8a70 0%, #17745e 100%);
  color: #ffffff;
  box-shadow: 0 12px 22px -14px rgba(23, 116, 94, 0.78);
}

.btn-save:hover:not(:disabled) {
  background: linear-gradient(180deg, #1b7d66 0%, #136650 100%);
}

.btn-confirm {
  background: linear-gradient(180deg, #27473c 0%, #1c362d 100%);
  color: #fffaf0;
  box-shadow: 0 12px 22px -16px rgba(22, 43, 36, 0.8);
}

.btn-confirm:hover:not(:disabled) {
  background: linear-gradient(180deg, #1f3b32 0%, #152a23 100%);
}

.action-buttons .btn:disabled {
  background: #ece7da;
  color: #89938b;
  border: 1px solid #e3dccb;
  box-shadow: none;
}

@media (max-width: 720px) {
  .action-pending {
    padding: 8px 16px 0;
    gap: 8px;
    align-items: flex-start;
  }

  .action-pending > .base-icon {
    margin-top: 2px;
  }

  .action-pending-text {
    display: block;
    font-size: 11.5px;
    line-height: 1.5;
  }

  .action-pending-text strong {
    display: block;
    font-size: 12.5px;
  }

  .action-pending-btn {
    min-height: 34px;
    padding: 0 10px;
    font-size: 12px;
  }

  .action-bar-inner {
    flex-direction: column;
    align-items: stretch;
    gap: 8px;
    padding: 9px 16px 10px;
  }

  .action-info {
    display: flex;
    align-items: center;
    gap: 10px;
  }

  .action-status-row {
    flex: none;
  }

  .action-status-label {
    font-size: 12.5px;
  }

  .action-hint {
    margin-top: 0;
    font-size: 11.5px;
    flex: 1;
    min-width: 0;
  }

  .action-buttons {
    gap: 9px;
  }

  .action-buttons .btn {
    flex: 1;
    min-width: 0;
    min-height: 48px;
    padding: 0 12px;
    border-radius: 14px;
    font-size: 15.5px;
  }
}
</style>
