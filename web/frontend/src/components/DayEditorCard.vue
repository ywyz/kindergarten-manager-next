<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { formatMonthDay, weekdayLabel } from '../core/calendar.ts'
import { LIMITS } from '../core/constants.ts'
import type { DayField, DayPlan } from '../core/types.ts'
import { autoResizeTextarea } from '../ui/dom.ts'
import BaseIcon from './BaseIcon.vue'

const props = defineProps<{
  day: DayPlan
  baseDay: DayPlan
  index: number
  disabled: boolean
  dirty: boolean
}>()

const emit = defineEmits<{
  (e: 'update', field: DayField, value: string): void
  (e: 'discard'): void
}>()

const morningEl = ref<HTMLTextAreaElement | null>(null)
const groupEl = ref<HTMLTextAreaElement | null>(null)

const weekday = computed(() => weekdayLabel(props.day.date))
const monthDay = computed(() => formatMonthDay(props.day.date))
const dayNumber = computed(() => {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(props.day.date)
  return match ? String(Number(match[3])) : ''
})

const changed = computed(
  () =>
    props.day.morning_talk_topic !== props.baseDay.morning_talk_topic ||
    props.day.group_activity_theme !== props.baseDay.group_activity_theme,
)

const morningCount = computed(() => props.day.morning_talk_topic.length)
const groupCount = computed(() => props.day.group_activity_theme.length)

function resizeAll(): void {
  autoResizeTextarea(morningEl.value)
  autoResizeTextarea(groupEl.value)
}

function handleInput(field: DayField, event: Event): void {
  const target = event.target as HTMLTextAreaElement | null
  if (target) autoResizeTextarea(target)
  emit('update', field, target ? target.value : '')
}

watch(
  () => [props.day.date, props.day.morning_talk_topic, props.day.group_activity_theme, props.disabled],
  () => {
    void nextTick(resizeAll)
  },
)

onMounted(() => {
  resizeAll()
  window.addEventListener('resize', resizeAll)
})

onBeforeUnmount(() => {
  window.removeEventListener('resize', resizeAll)
})
</script>

<template>
  <article
    id="day-editor-panel"
    class="card editor-card day-editor"
    role="tabpanel"
    :aria-label="`${weekday} ${monthDay} 编辑`"
  >
    <header class="editor-head">
      <div class="editor-head-main">
        <span class="day-number-badge" aria-hidden="true">
          <strong>{{ dayNumber }}</strong>
          <em>{{ weekday }}</em>
        </span>
        <div class="editor-head-text">
          <h2 class="editor-title">{{ weekday }} · {{ monthDay }}</h2>
          <p class="editor-sub">
            {{ changed ? '本日内容已修改，保存后搭班老师刷新可见' : '可留空，按孩子的兴趣与当天安排填写' }}
          </p>
        </div>
      </div>
      <div class="editor-head-actions">
        <span v-if="changed" class="changed-tag">已修改</span>
        <button v-if="dirty" type="button" class="text-btn small" :disabled="disabled" @click="emit('discard')">
          <BaseIcon name="undo" :size="15" />
          <span>放弃修改</span>
        </button>
      </div>
    </header>

    <div class="editor-fields">
      <div class="field-group">
        <label class="field-label" :for="`morning-${day.date}`">
          <span class="label-icon sun" aria-hidden="true"><BaseIcon name="sun" :size="16" /></span>
          <span>晨谈话题</span>
          <span class="field-optional">可留空</span>
        </label>
        <textarea
          :id="`morning-${day.date}`"
          ref="morningEl"
          class="textarea-input"
          :value="day.morning_talk_topic"
          :maxlength="LIMITS.dayTextMax"
          :disabled="disabled"
          rows="2"
          placeholder="例如：冬天里的小动物怎样过冬？"
          :aria-describedby="`morning-hint-${day.date}`"
          @input="handleInput('morning_talk_topic', $event)"
        ></textarea>
        <div class="field-foot">
          <span :id="`morning-hint-${day.date}`" class="field-hint">围绕季节、生活或孩子的发现展开</span>
          <span class="char-count" :class="{ near: morningCount >= 1800 }">{{ morningCount }} / {{ LIMITS.dayTextMax }}</span>
        </div>
      </div>

      <div class="field-group">
        <label class="field-label" :for="`group-${day.date}`">
          <span class="label-icon leaf" aria-hidden="true"><BaseIcon name="leaf" :size="16" /></span>
          <span>集体活动主题</span>
          <span class="field-optional">可留空</span>
        </label>
        <textarea
          :id="`group-${day.date}`"
          ref="groupEl"
          class="textarea-input"
          :value="day.group_activity_theme"
          :maxlength="LIMITS.dayTextMax"
          :disabled="disabled"
          rows="2"
          placeholder="例如：美术活动《暖暖的围巾》"
          :aria-describedby="`group-hint-${day.date}`"
          @input="handleInput('group_activity_theme', $event)"
        ></textarea>
        <div class="field-foot">
          <span :id="`group-hint-${day.date}`" class="field-hint">写下活动名称或简要思路，便于两位老师核对</span>
          <span class="char-count" :class="{ near: groupCount >= 1800 }">{{ groupCount }} / {{ LIMITS.dayTextMax }}</span>
        </div>
      </div>
    </div>
  </article>
</template>

<style scoped>
.editor-card {
  padding: 20px 22px 22px;
  min-width: 0;
}

.editor-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 18px;
}

.editor-head-main {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
}

.day-number-badge {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  width: 48px;
  height: 52px;
  border-radius: 15px;
  background: var(--emerald-soft);
  color: var(--emerald-deep);
  line-height: 1.1;
  flex: none;
}

.day-number-badge strong {
  font-size: 20px;
  font-weight: 800;
  font-variant-numeric: tabular-nums;
}

.day-number-badge em {
  font-style: normal;
  font-size: 10.5px;
  font-weight: 600;
  opacity: 0.85;
}

.editor-head-text {
  min-width: 0;
}

.editor-title {
  font-size: 17.5px;
  font-weight: 800;
  color: var(--pine);
  line-height: 1.4;
  letter-spacing: 0.01em;
}

.editor-sub {
  margin-top: 2px;
  font-size: 12.5px;
  color: var(--ink-muted);
  line-height: 1.55;
}

.editor-head-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  flex: none;
}

.changed-tag {
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--apricot-soft);
  color: var(--apricot-ink);
  font-size: 11.5px;
  font-weight: 700;
  white-space: nowrap;
}

.editor-fields {
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.field-group {
  min-width: 0;
}

@media (max-width: 720px) {
  .editor-card {
    padding: 16px 15px 17px;
    border-radius: 18px;
  }

  .editor-head {
    margin-bottom: 14px;
    flex-wrap: wrap;
    gap: 8px;
  }

  .day-number-badge {
    width: 44px;
    height: 48px;
    border-radius: 13px;
  }

  .day-number-badge strong {
    font-size: 18px;
  }

  .editor-title {
    font-size: 16.5px;
  }

  .editor-head-actions {
    margin-left: auto;
  }

  .editor-fields {
    gap: 16px;
  }

  .field-hint {
    font-size: 11.5px;
  }

  .char-count {
    font-size: 11.5px;
  }
}
</style>
