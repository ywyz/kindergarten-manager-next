<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { fieldValueText } from '../core/format.ts'
import type { ConflictChoice, ConflictState } from '../core/state.ts'
import { lockScroll, unlockScroll } from '../ui/scrollLock.ts'
import BaseIcon from './BaseIcon.vue'

const props = defineProps<{ conflict: ConflictState; baseVersion: number }>()

const emit = defineEmits<{
  (e: 'choose', fieldId: string, choice: ConflictChoice): void
  (e: 'choose-all', choice: ConflictChoice): void
  (e: 'apply'): void
  (e: 'take-latest'): void
  (e: 'retry'): void
}>()

const discardArmed = ref(false)

const review = computed(() => (props.conflict.status === 'review' ? props.conflict : null))
const latestVersion = computed(() => (review.value ? review.value.latest.version : null))
const conflicts = computed(() => review.value?.comparison.conflicts ?? [])
const remoteOnly = computed(() => review.value?.comparison.remoteOnly ?? [])
const localOnly = computed(() => review.value?.comparison.localOnly ?? [])
const sameCount = computed(
  () => review.value?.comparison.aligned.filter((field) => field.status === 'same').length ?? 0,
)
const unresolvedCount = computed(
  () => conflicts.value.filter((field) => !review.value?.choices[field.id]).length,
)

function choose(fieldId: string, choice: ConflictChoice): void {
  emit('choose', fieldId, choice)
}

function armedTakeLatest(): void {
  emit('take-latest')
}

watch(
  () => props.conflict,
  () => {
    discardArmed.value = false
  },
)

onMounted(() => {
  lockScroll()
})

onBeforeUnmount(() => {
  unlockScroll()
})
</script>

<template>
  <Teleport to="body">
    <div class="modal-backdrop conflict-backdrop">
      <section
        class="conflict-sheet"
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="conflict-title"
        aria-describedby="conflict-desc"
      >
        <header class="conflict-head">
          <div class="conflict-head-icon" aria-hidden="true">
            <BaseIcon name="alert" :size="24" />
          </div>
          <div class="conflict-head-text">
            <p class="eyebrow conflict-eyebrow">版本冲突 · 先核对再保存</p>
            <h2 id="conflict-title" class="conflict-title">对方已保存新版本，请先处理差异</h2>
            <p id="conflict-desc" class="conflict-desc">
              你开始编辑时是 <strong>{{ baseVersion > 0 ? `v${baseVersion}` : '尚未保存的空白周' }}</strong>，最新版本为
              <strong>{{ latestVersion !== null ? `v${latestVersion}` : '新版本' }}</strong>。你的输入都已保留，处理完成前不会覆盖对方已保存的内容，也不会自动保存。
            </p>
          </div>
        </header>

        <div class="conflict-body">
          <div v-if="conflict.status === 'loading'" class="conflict-state" role="status">
            <span class="spinner conflict-spinner" aria-hidden="true"></span>
            <p class="conflict-state-title">正在获取最新版本并对比差异…</p>
            <p class="conflict-state-sub">你的草稿原样保留，请稍候</p>
          </div>

          <div v-else-if="conflict.status === 'error'" class="conflict-state" role="alert">
            <span class="conflict-state-icon" aria-hidden="true"><BaseIcon name="alert" :size="24" /></span>
            <p class="conflict-state-title">暂时无法获取最新版本</p>
            <p class="conflict-state-sub">{{ conflict.message }}</p>
            <div class="conflict-state-actions">
              <button type="button" class="btn btn-primary" @click="emit('retry')">
                <BaseIcon name="refresh" :size="17" />
                <span>重新获取最新版本</span>
              </button>
            </div>
            <p class="conflict-state-tip">草稿仍保留在本页。需要连接服务获取最新版本后才能继续编辑或保存。</p>
          </div>

          <template v-else-if="review">
            <div class="conflict-summary" :class="{ 'has-conflicts': conflicts.length > 0 }">
              <BaseIcon :name="conflicts.length > 0 ? 'alert' : 'check-circle'" :size="18" />
              <p v-if="conflicts.length > 0">
                有 <strong>{{ conflicts.length }}</strong> 处双方改成了不同内容，需要你逐项选择保留哪一方；其余未冲突的改动会自动合并保留。
              </p>
              <p v-else>
                双方修改的是不同内容，没有相互覆盖，可以自动合并并保留全部改动。
              </p>
            </div>

            <section v-if="remoteOnly.length > 0" class="diff-section" aria-labelledby="diff-remote-title">
              <h3 id="diff-remote-title" class="diff-section-title">
                <span class="diff-dot remote" aria-hidden="true"></span>
                <span>自动保留对方的修改</span>
                <span class="diff-count">{{ remoteOnly.length }}</span>
              </h3>
              <ul class="diff-list">
                <li v-for="field in remoteOnly" :key="field.id" class="diff-row">
                  <span class="diff-label">{{ field.label }}</span>
                  <p class="diff-value">{{ fieldValueText(field, field.theirs) }}</p>
                </li>
              </ul>
            </section>

            <section v-if="localOnly.length > 0" class="diff-section" aria-labelledby="diff-local-title">
              <h3 id="diff-local-title" class="diff-section-title">
                <span class="diff-dot local" aria-hidden="true"></span>
                <span>自动保留你的修改</span>
                <span class="diff-count">{{ localOnly.length }}</span>
              </h3>
              <ul class="diff-list">
                <li v-for="field in localOnly" :key="field.id" class="diff-row">
                  <span class="diff-label">{{ field.label }}</span>
                  <p class="diff-value">{{ fieldValueText(field, field.mine) }}</p>
                </li>
              </ul>
            </section>

            <section v-if="conflicts.length > 0" class="diff-section" aria-labelledby="diff-conflict-title">
              <div class="diff-section-head">
                <h3 id="diff-conflict-title" class="diff-section-title conflict-title-row">
                  <span class="diff-dot conflict" aria-hidden="true"></span>
                  <span>需要你选择</span>
                  <span class="diff-count conflict">{{ conflicts.length }}</span>
                </h3>
                <div class="quick-choices">
                  <button type="button" class="text-btn small" @click="emit('choose-all', 'mine')">全部保留我的</button>
                  <span class="quick-sep" aria-hidden="true">·</span>
                  <button type="button" class="text-btn small" @click="emit('choose-all', 'theirs')">全部采用最新版本</button>
                </div>
              </div>

              <div class="conflict-list">
                <article
                  v-for="field in conflicts"
                  :key="field.id"
                  class="conflict-item"
                  :class="{ 'is-unanswered': !review.choices[field.id], 'is-answered': Boolean(review.choices[field.id]) }"
                >
                  <header class="conflict-item-head">
                    <h4 class="conflict-field-label">{{ field.label }}</h4>
                    <span v-if="!review.choices[field.id]" class="conflict-required">请选择</span>
                    <span v-else class="conflict-chosen">
                      已选择：{{ review.choices[field.id] === 'mine' ? '保留我的' : '采用最新版本' }}
                    </span>
                  </header>

                  <p class="conflict-origin">
                    <span class="conflict-origin-tag">原内容</span>
                    <span class="conflict-origin-text">{{ fieldValueText(field, field.base) }}</span>
                  </p>

                  <div class="conflict-options" role="radiogroup" :aria-label="`${field.label}：选择保留哪一方`">
                    <button
                      type="button"
                      role="radio"
                      class="conflict-option option-mine"
                      :class="{ 'is-selected': review.choices[field.id] === 'mine' }"
                      :aria-checked="review.choices[field.id] === 'mine'"
                      @click="choose(field.id, 'mine')"
                    >
                      <span class="option-radio" aria-hidden="true"></span>
                      <span class="option-body">
                        <span class="option-head">
                          <span class="option-title">保留我的修改</span>
                          <span class="option-tag mine">我的草稿</span>
                        </span>
                        <span class="option-text">{{ fieldValueText(field, field.mine) }}</span>
                      </span>
                    </button>

                    <button
                      type="button"
                      role="radio"
                      class="conflict-option option-theirs"
                      :class="{ 'is-selected': review.choices[field.id] === 'theirs' }"
                      :aria-checked="review.choices[field.id] === 'theirs'"
                      @click="choose(field.id, 'theirs')"
                    >
                      <span class="option-radio" aria-hidden="true"></span>
                      <span class="option-body">
                        <span class="option-head">
                          <span class="option-title">采用最新版本</span>
                          <span class="option-tag theirs">最新版本 v{{ review.latest.version }}</span>
                        </span>
                        <span class="option-text">{{ fieldValueText(field, field.theirs) }}</span>
                      </span>
                    </button>
                  </div>
                </article>
              </div>
            </section>

            <p v-if="sameCount > 0" class="conflict-same-note">
              <BaseIcon name="check" :size="15" />
              <span>另有 {{ sameCount }} 处双方改成了相同内容，无需选择。</span>
            </p>
          </template>
        </div>

        <footer v-if="review" class="conflict-foot">
          <template v-if="discardArmed">
            <div class="discard-confirm" role="alert">
              <p>
                <BaseIcon name="alert" :size="16" />
                <span>将放弃你本次的全部修改，直接采用最新版本 v{{ review.latest.version }} 的内容。</span>
              </p>
              <div class="discard-confirm-actions">
                <button type="button" class="btn btn-ghost btn-sm" @click="discardArmed = false">取消</button>
                <button type="button" class="btn btn-danger btn-sm" @click="armedTakeLatest">确认采用最新版本</button>
              </div>
            </div>
          </template>
          <template v-else>
            <button type="button" class="btn btn-ghost conflict-discard-btn" @click="discardArmed = true">
              放弃我的修改，采用最新版本 v{{ review.latest.version }}
            </button>
            <div class="conflict-foot-primary">
              <span v-if="unresolvedCount > 0" class="conflict-foot-hint">还有 {{ unresolvedCount }} 处未选择</span>
              <button
                type="button"
                class="btn btn-pine conflict-apply-btn"
                :disabled="unresolvedCount > 0"
                @click="emit('apply')"
              >
                <BaseIcon name="check" :size="19" />
                <span>{{ conflicts.length > 0 ? '应用选择并继续' : '采用合并结果并继续' }}</span>
              </button>
            </div>
          </template>
        </footer>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.conflict-backdrop {
  z-index: 100;
  padding: 20px;
}

.conflict-sheet {
  width: min(920px, 100%);
  max-height: 92dvh;
  display: flex;
  flex-direction: column;
  background: #fbf8f1;
  border: 1px solid var(--line);
  border-radius: 26px;
  box-shadow: var(--shadow-modal);
  animation: panelIn 0.22s ease-out;
  overflow: hidden;
}

.conflict-head {
  display: flex;
  align-items: flex-start;
  gap: 14px;
  padding: 20px 24px 16px;
  background: var(--surface);
  border-bottom: 1px solid var(--line);
  flex: none;
}

.conflict-head-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 46px;
  height: 46px;
  border-radius: 15px;
  background: var(--amber-soft);
  color: var(--amber);
  flex: none;
}

.conflict-head-text {
  min-width: 0;
}

.conflict-eyebrow {
  color: var(--amber);
}

.conflict-title {
  margin-top: 2px;
  font-size: 21px;
  font-weight: 800;
  color: var(--pine);
  line-height: 1.4;
}

.conflict-desc {
  margin-top: 5px;
  font-size: 13.5px;
  line-height: 1.7;
  color: var(--ink-soft);
}

.conflict-desc strong {
  color: var(--pine);
}

.conflict-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 16px 24px 20px;
  overscroll-behavior: contain;
}

.conflict-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  text-align: center;
  gap: 8px;
  padding: 48px 12px;
  min-height: 240px;
}

.conflict-spinner {
  width: 26px;
  height: 26px;
  border-color: var(--emerald);
  border-right-color: transparent;
  margin-bottom: 4px;
}

.conflict-state-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 52px;
  height: 52px;
  border-radius: 50%;
  background: var(--danger-soft);
  color: var(--danger);
  margin-bottom: 4px;
}

.conflict-state-title {
  font-size: 16px;
  font-weight: 800;
  color: var(--pine);
}

.conflict-state-sub {
  font-size: 13px;
  color: var(--ink-muted);
  line-height: 1.65;
  max-width: 420px;
  overflow-wrap: anywhere;
}

.conflict-state-actions {
  margin-top: 8px;
}

.conflict-state-tip {
  margin-top: 6px;
  font-size: 12px;
  color: var(--ink-muted);
  line-height: 1.6;
  max-width: 380px;
}

.conflict-summary {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  padding: 11px 13px;
  border-radius: 14px;
  background: var(--emerald-tint);
  border: 1px solid #cfe5db;
  color: #1f5042;
  font-size: 13.5px;
  line-height: 1.65;
}

.conflict-summary.has-conflicts {
  background: var(--amber-soft);
  border-color: #efd9ac;
  color: #6c460b;
}

.conflict-summary .base-icon {
  margin-top: 2px;
  flex: none;
}

.conflict-summary strong {
  font-weight: 800;
}

.diff-section {
  margin-top: 18px;
}

.diff-section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 9px;
}

.diff-section-title {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 14px;
  font-weight: 800;
  color: var(--ink);
  line-height: 1.5;
  margin-bottom: 9px;
}

.diff-section-head .diff-section-title {
  margin-bottom: 0;
}

.diff-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex: none;
}

.diff-dot.remote {
  background: var(--emerald);
}

.diff-dot.local {
  background: var(--apricot);
}

.diff-dot.conflict {
  background: #cf8a1f;
}

.diff-count {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 20px;
  height: 20px;
  padding: 0 6px;
  border-radius: 999px;
  background: var(--surface-tint);
  border: 1px solid var(--line);
  font-size: 11px;
  font-weight: 800;
  color: var(--ink-soft);
  font-variant-numeric: tabular-nums;
}

.diff-count.conflict {
  background: var(--amber-soft);
  border-color: #efd9ac;
  color: var(--amber);
}

.quick-choices {
  display: flex;
  align-items: center;
  gap: 2px;
}

.quick-sep {
  color: var(--ink-faint);
}

.diff-list {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.diff-row {
  padding: 10px 12px;
  border-radius: 13px;
  background: var(--surface);
  border: 1px solid var(--line);
}

.diff-label {
  display: block;
  font-size: 12px;
  font-weight: 700;
  color: var(--ink-muted);
  line-height: 1.5;
}

.diff-value {
  margin-top: 2px;
  font-size: 14px;
  line-height: 1.65;
  color: var(--ink);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: break-word;
}

.conflict-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.conflict-item {
  padding: 14px;
  border-radius: 16px;
  background: var(--surface);
  border: 1.5px solid var(--line);
  transition: border-color 0.15s ease;
}

.conflict-item.is-unanswered {
  border-color: #e6c793;
}

.conflict-item.is-answered {
  border-color: #cfe2da;
}

.conflict-item-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 8px;
}

.conflict-field-label {
  font-size: 15px;
  font-weight: 800;
  color: var(--pine);
  line-height: 1.45;
}

.conflict-required {
  padding: 1px 8px;
  border-radius: 999px;
  background: var(--amber-soft);
  color: var(--amber);
  font-size: 11px;
  font-weight: 700;
  white-space: nowrap;
}

.conflict-chosen {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--emerald-strong);
  white-space: nowrap;
}

.conflict-origin {
  display: flex;
  align-items: flex-start;
  gap: 7px;
  padding: 7px 9px;
  border-radius: 10px;
  background: var(--surface-tint);
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--ink-muted);
  margin-bottom: 10px;
}

.conflict-origin-tag {
  flex: none;
  font-weight: 700;
  color: var(--ink-soft);
}

.conflict-origin-text {
  min-width: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.conflict-options {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.conflict-option {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  width: 100%;
  padding: 11px 12px;
  border-radius: 13px;
  border: 1.5px solid var(--line);
  background: var(--surface-input);
  text-align: left;
  transition: border-color 0.15s ease, background-color 0.15s ease, box-shadow 0.15s ease;
  -webkit-tap-highlight-color: transparent;
}

.conflict-option:hover {
  border-color: var(--line-strong);
  background: var(--surface-pure);
}

.conflict-option:focus-visible {
  outline: none;
  border-color: var(--emerald);
  box-shadow: 0 0 0 3px rgba(28, 132, 106, 0.18);
}

.conflict-option.option-mine.is-selected {
  border-color: var(--apricot);
  background: var(--apricot-tint);
  box-shadow: 0 0 0 2px rgba(232, 146, 85, 0.16);
}

.conflict-option.option-theirs.is-selected {
  border-color: var(--emerald);
  background: var(--emerald-tint);
  box-shadow: 0 0 0 2px rgba(28, 132, 106, 0.14);
}

.option-radio {
  flex: none;
  width: 18px;
  height: 18px;
  margin-top: 2px;
  border-radius: 50%;
  border: 1.5px solid var(--line-strong);
  background: var(--surface-pure);
  position: relative;
  transition: border-color 0.15s ease;
}

.option-mine.is-selected .option-radio {
  border-color: var(--apricot-strong);
}

.option-theirs.is-selected .option-radio {
  border-color: var(--emerald);
}

.option-mine.is-selected .option-radio::after,
.option-theirs.is-selected .option-radio::after {
  content: "";
  position: absolute;
  inset: 3px;
  border-radius: 50%;
}

.option-mine.is-selected .option-radio::after {
  background: var(--apricot-strong);
}

.option-theirs.is-selected .option-radio::after {
  background: var(--emerald);
}

.option-body {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
  flex: 1;
}

.option-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px 7px;
}

.option-title {
  font-size: 13px;
  font-weight: 800;
  color: var(--ink);
}

.option-tag {
  padding: 0 6px;
  border-radius: 999px;
  font-size: 10.5px;
  font-weight: 700;
  line-height: 1.65;
}

.option-tag.mine {
  background: var(--apricot-soft);
  color: var(--apricot-ink);
}

.option-tag.theirs {
  background: var(--emerald-soft);
  color: var(--emerald-deep);
}

.option-text {
  display: block;
  font-size: 13.5px;
  line-height: 1.7;
  color: var(--ink);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: break-word;
  max-height: 190px;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding-right: 2px;
}

.conflict-same-note {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 12px;
  font-size: 12.5px;
  color: var(--ink-muted);
}

.conflict-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 13px 24px calc(15px + env(safe-area-inset-bottom));
  background: var(--surface);
  border-top: 1px solid var(--line);
  flex: none;
}

.conflict-foot-primary {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-left: auto;
}

.conflict-foot-hint {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--amber);
  white-space: nowrap;
}

.conflict-discard-btn {
  min-height: 44px;
  font-size: 13.5px;
  border-color: var(--line-strong);
  color: var(--ink-soft);
}

.conflict-apply-btn {
  min-height: 48px;
  padding: 0 22px;
}

.discard-confirm {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
  flex-wrap: wrap;
}

.discard-confirm p {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 13px;
  font-weight: 600;
  color: var(--danger-strong);
  line-height: 1.5;
}

.discard-confirm-actions {
  display: flex;
  gap: 8px;
  margin-left: auto;
}

.discard-confirm-actions .btn {
  min-height: 40px;
}

@media (max-width: 720px) {
  .conflict-backdrop {
    padding: 0;
    align-items: stretch;
  }

  .conflict-sheet {
    width: 100%;
    height: 100dvh;
    max-height: none;
    border-radius: 0;
    border: none;
  }

  .conflict-head {
    padding: calc(14px + env(safe-area-inset-top)) 16px 12px;
    gap: 10px;
  }

  .conflict-head-icon {
    width: 40px;
    height: 40px;
    border-radius: 13px;
  }

  .conflict-title {
    font-size: 18.5px;
  }

  .conflict-desc {
    font-size: 12.5px;
    line-height: 1.65;
  }

  .conflict-body {
    padding: 12px 14px 18px;
  }

  .conflict-summary {
    font-size: 13px;
    padding: 10px 11px;
  }

  .diff-section {
    margin-top: 15px;
  }

  .diff-section-head {
    align-items: flex-start;
  }

  .conflict-item {
    padding: 12px;
    border-radius: 15px;
  }

  .conflict-options {
    grid-template-columns: 1fr;
    gap: 8px;
  }

  .conflict-option {
    padding: 11px;
  }

  .option-text {
    max-height: 150px;
  }

  .conflict-foot {
    padding: 10px 14px calc(12px + env(safe-area-inset-bottom));
    flex-direction: column-reverse;
    align-items: stretch;
    gap: 8px;
  }

  .conflict-foot-primary {
    flex-direction: column;
    align-items: stretch;
    gap: 6px;
    margin-left: 0;
  }

  .conflict-foot-hint {
    text-align: center;
    white-space: normal;
  }

  .conflict-apply-btn {
    width: 100%;
    min-height: 50px;
  }

  .conflict-discard-btn {
    width: 100%;
    min-height: 42px;
    border-color: transparent;
    background: transparent;
    color: var(--ink-muted);
    font-size: 12.5px;
  }

  .discard-confirm {
    flex-direction: column;
    align-items: stretch;
  }

  .discard-confirm-actions {
    margin-left: 0;
  }

  .discard-confirm-actions .btn {
    flex: 1;
    min-height: 46px;
  }
}
</style>
