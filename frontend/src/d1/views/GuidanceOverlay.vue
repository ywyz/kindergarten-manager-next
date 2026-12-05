<script setup lang="ts">
/**
 * Dynamic page guidance (2026-11-30 teacher feedback).
 *
 * The guide is rendered by the shell, so workbench/todo/settings components
 * owned by another writer are observed read-only through their existing
 * data-d1 markers.  Steps are filtered against the current DOM on every view
 * change and DOM mutation: a step that belongs to a later operation only
 * appears when its real control exists, so this is not one static paragraph.
 * Every page can be skipped and replayed; completion/skip is local UI state.
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

interface GuidanceStep {
  id: string
  target: string
  title: string
  body: string
  /** Optional selector that must also exist for this step to be current. */
  when?: string
}

const props = defineProps<{
  view: string
  subview?: string
  /** One automatic display for this archive/profile; false keeps manual replay. */
  autoShow?: boolean
  autoReady?: boolean
  /** Optional Nextcloud component; its guidance is hidden when absent. */
  nextcloudInstalled?: boolean
}>()
const emit = defineEmits<{
  (e: 'auto-seen'): void
}>()
const stepsByPage: Record<string, GuidanceStep[]> = {
  setup: [
    { id: 'setup-identity', target: '[data-d1="setup"]', title: '先建立本机教师档案', body: '填写姓名、园所、班级和学期。档案只保存在本机；以后可在设置中修改。' },
    { id: 'setup-services', target: '[data-d1="setup-services-card"]', title: '可选：配置 AI 与备份', body: 'AI 用于生成，WebDAV 用于备份。现在可跳过，之后在设置里重看本引导。' },
    { id: 'setup-restore', target: '[data-d1="setup-restore"]', title: '已有备份？', body: '从备份恢复会先校验和预览，不会自动覆盖未知文件。' },
    { id: 'setup-finish', target: '[data-d1="initialize"]', title: '创建并进入', body: '创建档案后进入工作台；随时可以从左侧模块返回设置。' },
  ],
  'workbench-home': [
    { id: 'home', target: '[data-d1="workbench-home"]', title: '工作台', body: '从月历选择日期，打开已有日计划或新建；个人待办在右侧。' },
    { id: 'home-calendar', target: '[data-d1="home-calendar-grid"]', title: '月历与计划标记', body: '已有日计划的日期有不同标记。用上一月/下一月/今天切换，点日期打开或新建。' },
    { id: 'home-plan', target: '[data-d1="home-day-plan-status"]', title: '今天的日计划', body: '这里显示今天状态；点按钮直接打开或创建。' },
    { id: 'home-todos', target: '[data-d1="home-todos"]', title: '个人待办', body: '快速记录待办；如已配置 Nextcloud，保存后可自动同步。' },
    { id: 'home-todo-manage', target: '[data-d1="home-manage-todos"]', title: '完整待办管理', body: '批量选择、归档和立即同步都在个人待办页。' },
  ],
  'workbench-daily': [
    { id: 'daily-pane', target: '[data-d1="workbench-daily-pane"]', title: '日计划月历', body: '点日期打开已有计划或新建；切换月历/列表不改变记录。' },
    { id: 'daily-month', target: '[data-d1="daily-month-nav"]', title: '上一月 / 下一月 / 今天', body: '月历独立于学期；回到今天不会自动创建或修改计划。' },
    { id: 'daily-calendar', target: '[data-d1="calendar"]', title: '计划标记', body: '已有日计划的日期有不同标记；点日期后面的对话框再选择打开或新建。' },
    { id: 'daily-views', target: '[data-d1="daily-view-tabs"]', title: '月历与已保存计划', body: '列表可用于查找已保存计划；打开后编辑仍在日计划编辑器。' },
  ],
  'workbench-todos': [
    { id: 'todos', target: '[data-d1="workbench-todos"]', title: '个人待办', body: '输入标题即可快速新建；点击行编辑，勾选完成。' },
    { id: 'todos-input', target: '[data-d1="todo-quick-input"]', title: '快速新建', body: '回车提交；有未完成输入时离开会先提示。' },
    { id: 'todos-table', target: '[data-d1="todo-table"]', title: '编辑与批量操作', body: '选中多条后可归档或删除；归档记录仍可在归档视图查看。' },
    { id: 'todos-sync', target: '[data-d1="todo-sync-now"]', title: '同步与状态', body: '手动同步会保留当前输入；同步失败不会删除本地待办。' },
  ],
  'weekly-plans': [
    { id: 'weekly-list', target: '[data-d1="weekly-plans"]', title: '周计划列表', body: '先选学期和周；已有周计划直接打开，没有时可新建。' },
    { id: 'weekly-create', target: '[data-d1="create-week"]', title: '新建一周', body: '选择周一日期后预览创建；已存在的周会直接打开，不会重复创建。' },
    { id: 'weekly-open', target: '[data-d1="weekly-plan-open"]', title: '继续编辑', body: '列表里的“打开”进入一周总览；来源、确认和历史都在编辑页。' },
  ],
  observations: [
    { id: 'obs-list', target: '[data-d1="obs-list"]', title: '游戏观察记录', body: '列表只显示本班记录；点“打开”进入填写。' },
    { id: 'obs-create', target: '[data-d1="obs-create"]', title: '新建观察记录', body: '先确定记录类型和学期；已有的同日期记录会明确提示。' },
    { id: 'obs-open', target: '[data-d1="obs-open"]', title: '继续填写', body: '打开已有记录后，正文、照片、AI 候选和历史都在同一页。' },
  ],
  'curriculum-plans': [
    { id: 'cur-plan-list', target: '[data-d1="curriculum-plans-table"]', title: '课程审议列表', body: '表格显示本班记录；继续填写进入原稿和调整。' },
    { id: 'cur-plan-create', target: '[data-d1="curriculum-create"]', title: '新建课程审议', body: '创建后先核对班级、日期和活动名称，再填写原稿。' },
    { id: 'cur-plan-open', target: '[data-d1="curriculum-open"]', title: '继续填写', body: '已有记录不会因新建而覆盖；历史版本在编辑页任务入口。' },
  ],
  'listening-records': [
    { id: 'listen-list', target: '[data-d1="listening-records-cards"]', title: '一对一倾听记录', body: '按学期显示；打开记录继续填写五个领域。' },
    { id: 'listen-create', target: '[data-d1="listening-create"]', title: '新建倾听记录', body: '填写幼儿姓名后创建；同名记录用标识区分。' },
    { id: 'listen-open', target: '[data-d1="listening-open-record"]', title: '继续填写', body: '打开后正文、照片、AI 候选和历史版本都在编辑页。' },
  ],
  settings: [
    { id: 'settings-layout', target: '[data-d1="settings-layout"]', title: '设置', body: '档案、班级、学期、AI、备份和数据边界都在左侧分组。' },
    { id: 'settings-profile', target: '[data-d1="edit-profile"]', title: '教师档案', body: '修改后先预览再确认；取消保持原档案。' },
    { id: 'settings-class', target: '[data-d1="edit-class"]', title: '班级', body: '班级年级和教师信息影响计划与导出，先核对再保存。' },
    { id: 'settings-collab', target: '[data-d1="settings-page-collaboration"]', title: '在线协作', body: '未连接时显示一次性码入口；连接后选择同园同班。' },
    { id: 'settings-backup', target: '[data-d1="settings-backup-embedded"]', title: '备份', body: '完整/增量备份与恢复都在这里；外部文件不会被清理。' },
  ],
  'settings-collaboration': [
    { id: 'collab-page', target: '[data-d1="collaboration"]', title: '在线协作', body: '输入管理员发的一次性码连接；未连接也可继续使用本地功能。' },
    { id: 'collab-code', target: '[data-d1="collaboration-redeem-code"]', title: '一次性码', body: '成功连接后选择班级；不会上传本地原始教案、反思或儿童资料。' },
    { id: 'collab-preview', target: '[data-d1="collaboration-preview"]', title: '确认班级', body: '先查看同园同班信息再确认；可随时返回设置。' },
  ],
  editor: [
    { id: 'daily-doc', target: '[data-d1="daily-doc-head"]', title: '一日活动计划', body: '正文按晨间、晨谈、集体、活动后、下午户外和反思连续排列；左侧目录只定位。' },
    { id: 'daily-actions', target: '[data-d1="editor-actions-rail"]', title: '主操作在右侧', body: '保存、导出、拆分和修改指定内容都在这里；Ctrl+S 也可以保存当前文稿。' },
    { id: 'daily-modify', target: '[data-d1="open-modify"]', title: '修改指定内容', body: '选一栏并填写要求即可发起；候选可原位编辑后采用或取消，不会强制另开对照。' },
    { id: 'daily-inline', target: '[data-d1="inline-edit-group"]', title: '活动卡直接编辑', body: '每张活动卡点“直接编辑”后可在卡内修改，停止输入会自动保存为新版本。' },
    { id: 'daily-candidate', target: '[data-d1="candidate-inline"]', title: '候选就在活动卡旁', body: '直接改候选文字，再“采用并保存”或“取消本次编辑”；取消不会污染原稿。', when: '[data-d1="candidate-inline"]' },
    { id: 'daily-adapt', target: '[data-d1="split-adapt-inline"]', title: '适龄修改可对照', body: '拆分后的适龄结果可查看、修改或取消；右侧“同意适龄修改”也使用同一份结果。', when: '[data-d1="split-adapt-inline"]' },
    { id: 'daily-share', target: '[data-d1="daily-share-toggle"]', title: '分享同意在辅助下', body: '开关随时可改；开启后保存成功会自动更新同一活动，关闭后不再上传。', when: '[data-d1="daily-share-toggle"]' },
    { id: 'daily-clear', target: '[data-d1="clear-current-plan"]', title: '清空仅当前这份', body: '需要确认；只清空当前日计划正文并保存新版本，其它日期和历史版本不删除。' },
    { id: 'daily-export', target: '[data-d1="open-export"]', title: '导出 Word', body: '导出使用已保存内容；保存失败会指出真实字段，修正后再导出。' },
    { id: 'daily-tasks', target: '[data-d1="open-tasks"]', title: '任务与版本历史', body: 'AI 任务、候选和版本历史统一在“任务”里查看。' },
  ],
  'weekly-editor': [
    { id: 'weekly-overview', target: '[data-d1="weekly-overview"]', title: '一周总览可直接填', body: '主题和每个教学日的晨谈、集体活动可直接修改；修改会保留为本周覆盖。' },
    { id: 'weekly-days', target: '[data-d1="weekly-daily-table"]', title: '每日两行', body: '晨间谈话和集体活动按周一至周五排列；没有日计划的日期也可以直接填写。' },
    { id: 'weekly-games', target: '[data-d1="weekly-framework-games"]', title: '本周游戏', body: '两个集体游戏会按日期带入不同来源并去重；也可在本栏直接改字，来源历史不变。' },
    { id: 'weekly-columns', target: '[data-d1="weekly-columns"]', title: '四个本周栏目', body: '本周重点、环境创设、生活习惯培养各 3 条，家园共育 1 条；可直接编辑。', when: '[data-d1="weekly-columns"]' },
    { id: 'weekly-materials', target: '[data-d1="weekly-materials-input"]', title: '材料准备', body: '生成并采用后可在这里直接编辑，自动保存；保存的是本周草稿。', when: '[data-d1="weekly-materials-input"]' },
    { id: 'weekly-save', target: '[data-d1="weekly-save"]', title: '保存当前周', body: 'Ctrl+S 等同此按钮；保存失败会定位到具体游戏、日期或栏目。' },
    { id: 'weekly-export', target: '[data-d1="weekly-export"]', title: '导出已确认版本', body: '导出前需要确认当前草稿；已确认版本、来源和调整记录都会保留。' },
  ],
  'observation-editor': [
    { id: 'obs-editor', target: '[data-d1="obs-editor"]', title: '游戏观察', body: '先填基本资料与观察正文；右侧“任务”查看 AI 候选和历史。' },
    { id: 'obs-basic', target: '[data-d1="obs-basic"]', title: '基本资料', body: '幼儿、日期、观察者和场地只保存在本机档案。' },
    { id: 'obs-ai', target: '[data-d1="obs-ai"]', title: 'AI 候选', body: '生成后可逐栏编辑再采用；采用会写入当前记录，取消不会改动原稿。' },
    { id: 'obs-save', target: '[data-d1="obs-save"]', title: '自动保存与手动保存', body: '已采用或教师活动区可直接点击修改；停止输入会自动保存，也可手动保存。' },
    { id: 'obs-export', target: '[data-d1="obs-export"]', title: '导出与历史', body: '导出当前已保存版本；历史版本在任务入口中查看。' },
  ],
  'curriculum-editor': [
    { id: 'cur-form', target: '[data-d1="curriculum-form"]', title: '课程审议', body: '左侧目录定位栏目；正文可直接阅读，点“编辑”修改独立副本。' },
    { id: 'cur-basic', target: '[data-d1="curriculum-basic-card"]', title: '基本信息', body: '活动名称、班级和日期先核对，再填写原稿与调整。' },
    { id: 'cur-ai', target: '[data-d1="curriculum-ai-generate"]', title: 'AI 审议', body: '生成候选后可编辑再采用；取消和失败都保留原稿。' },
    { id: 'cur-revised', target: '[data-d1="curriculum-edit-revised"]', title: '二次稿', body: '采用或手工填写后，二次稿可直接编辑，保存写入新版本。' },
    { id: 'cur-save', target: '[data-d1="curriculum-save"]', title: '保存与冲突', body: 'Ctrl+S 保存当前文稿；版本冲突时保留输入并提示处理。' },
    { id: 'cur-export', target: '[data-d1="curriculum-export"]', title: '导出', body: '导出使用已保存版本；失败原因会显示在导出窗口。' },
  ],
  'listening-editor': [
    { id: 'listen-rail', target: '[data-d1="listening-operations-rail"]', title: '一对一倾听', body: '主操作在右侧；左栏切换领域，正文可直接阅读。' },
    { id: 'listen-nav', target: '[data-d1="listening-section-nav"]', title: '领域与记录', body: '五个领域分别填写；每组记录可增删和排序。' },
    { id: 'listen-ai', target: '[data-d1="listening-ai-entry"]', title: 'AI 候选', body: '生成或定向修改后先查看候选，可编辑再采用；取消不写正文。' },
    { id: 'listen-edit', target: '[data-d1="listening-edit-dialog"]', title: '编辑当前栏', body: '编辑独立副本，确定后填回草稿；取消保持原样。', when: '[data-d1="listening-edit-dialog"]' },
    { id: 'listen-save', target: '[data-d1="listening-editor-save"]', title: '保存', body: 'Ctrl+S 保存当前文稿；自动保存与离开守卫沿用现有版本处理。' },
    { id: 'listen-export', target: '[data-d1="listening-editor-export"]', title: '导出', body: '导出已保存记录；合册导出保留历史版本。' },
  ],
}

const index = ref(0)
const visible = ref(false)
const activeSteps = ref<GuidanceStep[]>([])
const autoAnnounced = ref(false)
const rect = ref<{ top: number; left: number } | null>(null)
let observer: MutationObserver | null = null
let refreshTimer: ReturnType<typeof setTimeout> | null = null
let emptyRefreshTimer: ReturnType<typeof setTimeout> | null = null
let interactionUntil = 0

const pageKey = computed(() => props.view === 'workbench'
  ? `workbench-${props.subview ?? 'home'}`
  : props.view)
/**
 * A step may carry a closing sentence that only applies when the optional
 * Nextcloud component is installed; local guidance always stays.
 */
function withOptionalBody(step: GuidanceStep): GuidanceStep {
  if (step.id !== 'home-todos' || props.nextcloudInstalled === true) return step
  return {
    ...step,
    body: '快速记录待办；新建、编辑和完成都只写入本机个人待办。',
  }
}
const pageSteps = computed(() =>
  (stepsByPage[pageKey.value] ?? []).map(withOptionalBody))

const current = computed(() => activeSteps.value[index.value] ?? null)
const canReplay = computed(() => pageSteps.value.length > 0)

function selectorExists(selector: string): boolean {
  if (typeof document === 'undefined') return false
  try {
    return Boolean(document.querySelector(selector))
  } catch {
    return false
  }
}

function refreshSteps(): void {
  const previousId = current.value?.id
  const nextSteps = pageSteps.value.filter((step) =>
    selectorExists(step.target) && (!step.when || selectorExists(step.when)))
  if (!nextSteps.length) {
    // A view transition can temporarily remove the next anchor. Keep the
    // current card briefly instead of collapsing between two clicks; hide it
    // only if the page still has no matching step after settling.
    if (!visible.value) {
      activeSteps.value = []
      rect.value = null
      return
    }
    if (emptyRefreshTimer === null) {
      emptyRefreshTimer = setTimeout(() => {
        emptyRefreshTimer = null
        const stillEmpty = !pageSteps.value.some((step) =>
          selectorExists(step.target) && (!step.when || selectorExists(step.when)))
        if (stillEmpty) {
          visible.value = false
          activeSteps.value = []
          rect.value = null
        }
      }, 700)
    }
    return
  }
  if (emptyRefreshTimer !== null) {
    clearTimeout(emptyRefreshTimer)
    emptyRefreshTimer = null
  }
  activeSteps.value = nextSteps
  const previousIndex = previousId
    ? activeSteps.value.findIndex((step) => step.id === previousId)
    : -1
  index.value = previousIndex >= 0
    ? previousIndex
    : Math.min(index.value, activeSteps.value.length - 1)
  maybeAutoShow()
  updatePosition()
}

function maybeAutoShow(): void {
  if (
    visible.value
    || autoAnnounced.value
    || !props.autoShow
    || props.autoReady === false
    || !activeSteps.value.length
  ) return
  visible.value = true
  // Mark on the first actual display, not only on Skip/Finish: closing the
  // app at any later moment must not replay guidance at the next launch.
  autoAnnounced.value = true
  emit('auto-seen')
  void nextTick().then(updatePosition)
}

function updatePosition(): void {
  if (typeof window === 'undefined' || !current.value) {
    rect.value = null
    return
  }
  const target = document.querySelector(current.value.target) as HTMLElement | null
  if (!target) {
    rect.value = null
    return
  }
  const bounds = target.getBoundingClientRect()
  if (bounds.width <= 0 && bounds.height <= 0) {
    rect.value = null
    return
  }
  const width = 330
  const gap = 12
  let left = bounds.right + gap
  if (left + width > window.innerWidth - 12) left = bounds.left - width - gap
  if (left < 12) left = Math.max(12, Math.min(window.innerWidth - width - 12, bounds.left))
  const top = Math.max(12, Math.min(window.innerHeight - 210, bounds.top))
  rect.value = { top, left }
}

function show(): void {
  refreshSteps()
  if (!activeSteps.value.length) {
    visible.value = false
    return
  }
  index.value = 0
  visible.value = true
  void nextTick().then(updatePosition)
}

function replay(): void {
  show()
}

function skip(): void {
  visible.value = false
}

function next(): void {
  if (index.value + 1 >= activeSteps.value.length) {
    visible.value = false
    return
  }
  index.value += 1
  interactionUntil = Date.now() + 700
  void nextTick().then(updatePosition)
}

function previous(): void {
  if (index.value <= 0) return
  index.value -= 1
  interactionUntil = Date.now() + 700
  void nextTick().then(updatePosition)
}

function scheduleRefresh(delay: number): void {
  if (refreshTimer !== null) clearTimeout(refreshTimer)
  refreshTimer = setTimeout(() => {
    refreshTimer = null
    refreshSteps()
  }, Math.max(0, delay))
}

function onMutations(mutations: MutationRecord[]): void {
  const card = typeof document !== 'undefined'
    ? document.querySelector('[data-d1="guidance-overlay"]')
    : null
  // The guide's own next/previous re-render is not a page change; never let
  // it trigger a second refresh loop.
  if (card && mutations.length && mutations.every((mutation) => card.contains(mutation.target))) {
    return
  }
  const now = Date.now()
  if (now < interactionUntil) {
    // A genuine external/list mutation arrived while Next/Previous is being
    // kept stable. Defer, do not discard: after the guard the new page may
    // have gained its second/later target (for example a list that renders
    // just after the module switch).
    scheduleRefresh(interactionUntil - now + 40)
    return
  }
  scheduleRefresh(60)
}

function onResize(): void {
  if (visible.value) updatePosition()
}

watch(pageKey, () => {
  // A previous page's Next/Previous guard must never suppress the new page's
  // first genuine list/target mutations.
  interactionUntil = 0
  if (refreshTimer !== null) {
    clearTimeout(refreshTimer)
    refreshTimer = null
  }
  visible.value = false
  activeSteps.value = []
  if (emptyRefreshTimer !== null) {
    clearTimeout(emptyRefreshTimer)
    emptyRefreshTimer = null
  }
  index.value = 0
  if (typeof document === 'undefined') return
  void nextTick().then(() => {
    refreshSteps()
    maybeAutoShow()
  })
}, { immediate: true })

watch(
  () => [props.autoShow, props.autoReady] as const,
  () => maybeAutoShow(),
)

onMounted(() => {
  if (typeof document !== 'undefined' && document.body) {
    observer = new MutationObserver(onMutations)
    observer.observe(document.body, { childList: true, subtree: true })
  }
  if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    window.addEventListener('resize', onResize)
  }
  void nextTick().then(() => {
    refreshSteps()
    maybeAutoShow()
  })
})

onBeforeUnmount(() => {
  observer?.disconnect()
  observer = null
  if (refreshTimer !== null) clearTimeout(refreshTimer)
  if (emptyRefreshTimer !== null) clearTimeout(emptyRefreshTimer)
  if (typeof window !== 'undefined' && typeof window.removeEventListener === 'function') {
    window.removeEventListener('resize', onResize)
  }
})

defineExpose({ replay, refresh: refreshSteps })
</script>

<template>
  <Teleport to="body">
    <div
      v-if="visible && current"
      class="kgm-guidance-card"
      data-d1="guidance-overlay"
      :style="rect ? { top: `${rect.top}px`, left: `${rect.left}px` } : undefined"
      role="dialog"
      aria-live="polite"
    >
      <div class="kgm-guidance-head">
        <span class="kgm-guidance-step">{{ index + 1 }} / {{ activeSteps.length }}</span>
        <button type="button" class="kgm-guidance-close" aria-label="跳过本页引导" data-d1="guidance-skip" @click="skip">跳过</button>
      </div>
      <h4>{{ current.title }}</h4>
      <p>{{ current.body }}</p>
      <div class="kgm-guidance-actions">
        <button type="button" :disabled="index === 0" data-d1="guidance-previous" @click="previous">上一步</button>
        <button type="button" class="primary" data-d1="guidance-next" @click="next">
          {{ index + 1 >= activeSteps.length ? '完成' : '下一步' }}
        </button>
      </div>
    </div>
    <button
      v-else-if="canReplay"
      type="button"
      class="kgm-guidance-replay"
      data-d1="guidance-replay"
      @click="replay"
    >
      页面引导
    </button>
  </Teleport>
</template>

<style scoped>
.kgm-guidance-card {
  position: fixed;
  z-index: 2600;
  width: 330px;
  max-width: calc(100vw - 24px);
  padding: 14px 16px;
  border: 1px solid var(--kgm-border);
  border-radius: 12px;
  background: var(--kgm-surface);
  color: var(--kgm-text);
  box-shadow: 0 10px 32px rgba(0, 0, 0, 0.18);
  font-size: 0.86rem;
  line-height: 1.55;
}
.kgm-guidance-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.kgm-guidance-step {
  color: var(--kgm-muted);
  font-size: 0.76rem;
}
.kgm-guidance-close,
.kgm-guidance-actions button,
.kgm-guidance-replay {
  border: 1px solid var(--kgm-border);
  border-radius: 8px;
  background: var(--kgm-bg);
  color: inherit;
  cursor: pointer;
  font: inherit;
  padding: 4px 10px;
}
.kgm-guidance-close {
  border: 0;
  color: var(--kgm-muted);
}
.kgm-guidance-card h4 {
  margin: 8px 0 4px;
  font-size: 0.98rem;
}
.kgm-guidance-card p {
  margin: 0 0 10px;
  white-space: pre-wrap;
}
.kgm-guidance-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
.kgm-guidance-actions button.primary {
  border-color: var(--kgm-accent);
  background: var(--kgm-accent);
  color: var(--kgm-surface);
}
.kgm-guidance-actions button:disabled {
  opacity: 0.5;
  cursor: default;
}
.kgm-guidance-replay {
  position: fixed;
  right: 18px;
  bottom: 18px;
  z-index: 2500;
  box-shadow: 0 4px 16px rgba(0, 0, 0, 0.16);
  font-size: 0.8rem;
}
</style>
