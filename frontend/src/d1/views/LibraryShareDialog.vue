<script setup lang="ts">
/**
 * Share one saved daily plan to the school activity library.
 *
 * Only the five agreed sections, projected onto their public fields, leave the
 * local archive.  The teacher can edit the preview, redact names and delete
 * text/groups/games before publishing or appending a revision.  Unsaved edits
 * are never used: the dialog offers to return to the editor or explicitly use
 * the most recently saved content.
 */
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import {
  LIBRARY_GRADE_LABELS,
  LIBRARY_SECTIONS,
  LIBRARY_CONTENT_SCHEMA_VERSION,
  createLibraryApi,
  libraryTitleFromSelectedSections,
  libraryErrorMessage,
  librarySectionHasContent,
  libraryShareContentError,
  libraryTagsText,
  parseLibraryTags,
  parseNameList,
  projectLibrarySectionContent,
  redactLibrarySectionNames,
  type LibraryActivityDetail,
  type LibraryAgeBand,
  type LibrarySectionCode,
  type LibrarySectionContent,
  type LibraryShareInput,
} from '../library'
import type { AdoptedContent } from '../../types'

const props = defineProps<{
  open: boolean
  mode: 'create' | 'update'
  prefill: LibraryActivityDetail | null
  savedContent: AdoptedContent
  planDate: string
  currentGrade: LibraryAgeBand
  dirty: boolean
  frozen: boolean
}>()

const emit = defineEmits<{
  (e: 'update:open', value: boolean): void
  (e: 'saved', detail: LibraryActivityDetail): void
}>()

interface SectionDraft {
  code: LibrarySectionCode
  label: string
  enabled: boolean
  content: any
}

interface FieldSpec {
  key: string
  label: string
  rows?: number
}

const title = ref('')
const ageBand = ref<LibraryAgeBand>('middle')
const summary = ref('')
const tagsText = ref('')
const teachingTip = ref('')
const redactNamesText = ref('')
const sections = ref<SectionDraft[]>([])
const useSavedContent = ref(false)
/** Once the teacher types a title, section changes never replace it. */
const titleTouched = ref(false)
const busy = ref(false)
const errorText = ref('')
let submitSeq = 0

const OBJECT_FIELDS: Partial<Record<LibrarySectionCode, FieldSpec[]>> = {
  morning_talk: [
    { key: 'topic', label: '话题' },
    { key: 'questions', label: '问题设计', rows: 4 },
  ],
  group_activity: [
    { key: 'theme', label: '活动主题' },
    { key: 'objectives', label: '目标', rows: 4 },
    { key: 'preparation', label: '准备', rows: 3 },
    { key: 'key_points', label: '重点', rows: 2 },
    { key: 'difficult_points', label: '难点', rows: 2 },
    { key: 'process', label: '过程', rows: 6 },
  ],
  afternoon_outdoor: [
    { key: 'observation_focus', label: '重点观察' },
    { key: 'objectives', label: '目标', rows: 2 },
    { key: 'guidance', label: '指导', rows: 2 },
    { key: 'support_strategy', label: '支持策略', rows: 2 },
  ],
}

const GROUP_FIELDS: Partial<Record<LibrarySectionCode, FieldSpec[]>> = {
  morning_games: [
    { key: 'focus_guidance', label: '重点指导（游戏名称）' },
    { key: 'shared_objectives', label: '共用目标', rows: 2 },
    { key: 'guidance_points', label: '指导要点', rows: 2 },
  ],
  post_group_games: [
    { key: 'focus_guidance', label: '重点指导（区域名称）' },
    { key: 'objectives', label: '目标', rows: 2 },
    { key: 'guidance', label: '指导', rows: 2 },
    { key: 'support_strategy', label: '支持策略', rows: 2 },
  ],
}

const showSavedWarning = computed(
  () => props.mode === 'create' && props.dirty && !useSavedContent.value,
)
const dialogTitle = computed(() =>
  props.mode === 'update'
    ? `发布修订${props.prefill ? `（当前第 ${props.prefill.version_no} 版）` : ''}`
    : '分享到园本活动库',
)
const enabledSections = computed(() =>
  sections.value.filter(
    (section) => section.enabled && librarySectionHasContent(section.code, section.content),
  ),
)
const canPublish = computed(
  () =>
    !busy.value
    && !props.frozen
    && title.value.trim() !== ''
    && enabledSections.value.length > 0,
)
const kindLabel = computed(() => {
  if (props.mode !== 'update') return ''
  return props.prefill
    ? `将把第 ${props.prefill.version_no} 版修订为下一版本。`
    : '将把所选活动修订为下一版本。'
})

function initialize(): void {
  submitSeq += 1
  busy.value = false
  errorText.value = ''
  redactNamesText.value = ''
  useSavedContent.value = props.mode === 'update' || !props.dirty
  const prefill = props.mode === 'update' ? props.prefill : null
  titleTouched.value = props.mode === 'update'
  title.value = prefill?.title ?? '园本活动'
  ageBand.value = prefill?.age_band ?? props.currentGrade
  summary.value = prefill?.summary ?? ''
  tagsText.value = libraryTagsText(prefill?.tags ?? [])
  teachingTip.value = prefill?.teaching_tip ?? ''
  const byCode = new Map(
    (prefill?.sections ?? []).map((section) => [section.section_code, section]),
  )
  sections.value = LIBRARY_SECTIONS.map((meta) => {
    const existing = byCode.get(meta.code)
    if (prefill) {
      return {
        code: meta.code,
        label: meta.label,
        enabled: !!existing,
        content: existing
          ? projectLibrarySectionContent(meta.code, {
              [meta.code]: existing.content,
            })
          : projectLibrarySectionContent(meta.code, {}),
      }
    }
    const content = projectLibrarySectionContent(meta.code, props.savedContent)
    return {
      code: meta.code,
      label: meta.label,
      // A voluntary new share starts with nothing selected: the teacher must
      // make an explicit choice.  Existing-version updates above preselect
      // exactly the sections already in that version.
      enabled: false,
      content,
    }
  })
}

watch(
  () => props.open,
  (open) => {
    if (open) initialize()
    else submitSeq += 1
  },
  { immediate: true },
)

function onUpdate(value: boolean): void {
  if (!value && busy.value) return
  if (!value) submitSeq += 1
  emit('update:open', value)
}

function useSaved(): void {
  useSavedContent.value = true
}

function onTitleInput(): void {
  titleTouched.value = true
}

function onSectionToggle(): void {
  if (props.mode === 'update' || titleTouched.value) return
  title.value = libraryTitleFromSelectedSections(
    enabledSections.value.map((section) => ({
      section_code: section.code,
      content: section.content,
    })),
  )
}

function backToEdit(): void {
  emit('update:open', false)
}

function objectFields(section: SectionDraft): FieldSpec[] {
  return OBJECT_FIELDS[section.code] ?? []
}

function groupFields(section: SectionDraft): FieldSpec[] {
  return GROUP_FIELDS[section.code] ?? []
}

function groups(section: SectionDraft): any[] {
  return Array.isArray(section.content) ? section.content : []
}

function gamesOf(content: any): any[] {
  return Array.isArray(content?.games) ? content.games : []
}

function asObject(section: SectionDraft): Record<string, string> {
  return section.content as Record<string, string>
}

function addGame(section: SectionDraft, group: any): void {
  group.games.push({ name: '' })
}

function removeGame(section: SectionDraft, group: any, index: number | string): void {
  group.games.splice(Number(index), 1)
}

function removeGroup(section: SectionDraft, index: number | string): void {
  if (Array.isArray(section.content)) section.content.splice(Number(index), 1)
}

function redactAll(): void {
  const names = parseNameList(redactNamesText.value)
  if (!names.length) {
    ElMessage.info('请先填写需要去掉的姓名，用顿号或换行分隔')
    return
  }
  sections.value = sections.value.map((section) =>
    section.enabled
      ? {
          ...section,
          content: redactLibrarySectionNames(
            section.content as LibrarySectionContent,
            names,
          ),
        }
      : section,
  )
  ElMessage.success('已把所选姓名替换为“某某”，请继续核对预览文字')
}

function buildSections() {
  return enabledSections.value.map((section) => ({
    section_code: section.code,
    content_schema_version: LIBRARY_CONTENT_SCHEMA_VERSION,
    content: projectLibrarySectionContent(section.code, {
      [section.code]: section.content,
    }),
  }))
}

async function publish(): Promise<void> {
  if (busy.value || props.frozen) return
  if (!title.value.trim()) {
    errorText.value = '请填写活动标题'
    return
  }
  const built = buildSections()
  if (!built.length) {
    errorText.value = '请至少勾选一个有内容的栏目'
    return
  }
  for (const section of built) {
    const issue = libraryShareContentError(section.section_code, section.content)
    if (issue) {
      errorText.value = issue
      return
    }
  }
  const tags = parseLibraryTags(tagsText.value)
  if (tags.length > 12) {
    errorText.value = '标签最多 12 个'
    return
  }
  if (tags.some((tag) => tag.length > 24)) {
    errorText.value = '每个标签最多 24 个字符'
    return
  }
  if (props.mode === 'update' && !props.prefill) {
    errorText.value = '缺少要修订的活动版本，请重新打开'
    return
  }
  const payload: LibraryShareInput = {
    title: title.value.trim(),
    age_band: ageBand.value,
    summary: summary.value.trim() || null,
    tags,
    teaching_tip: teachingTip.value.trim() || null,
    sections: built,
  }
  const generation = ++submitSeq
  busy.value = true
  errorText.value = ''
  try {
    const api = createLibraryApi()
    const detail =
      props.mode === 'update' && props.prefill
        ? await api.update(props.prefill.id, {
            ...payload,
            expected_version_no: props.prefill.version_no,
          })
        : await api.create(payload)
    if (generation !== submitSeq) return
    ElMessage.success(props.mode === 'update' ? '已发布下一版本' : '已分享到园本活动库')
    emit('saved', detail)
    emit('update:open', false)
  } catch (err) {
    if (generation !== submitSeq) return
    errorText.value = libraryErrorMessage(
      err,
      props.mode === 'update' ? '发布修订失败，请稍后重试' : '分享失败，请稍后重试',
    )
  } finally {
    if (generation === submitSeq) busy.value = false
  }
}
</script>

<template>
  <el-dialog
    :model-value="props.open"
    :title="dialogTitle"
    width="min(920px, 96vw)"
    :close-on-click-modal="false"
    :close-on-press-escape="!busy"
    append-to-body
    data-d1="library-share-dialog"
    @update:model-value="onUpdate"
  >
    <div v-if="showSavedWarning" class="library-share-warning" data-d1="library-share-saved-warning">
      <el-alert
        type="warning"
        :closable="false"
        title="当前日计划有未保存的编辑：本次分享会取最近保存的内容，不会包含尚未保存的输入。"
      />
      <p class="muted">
        如需分享刚输入的内容，请先返回编辑器保存；返回不会丢失当前编辑现场。
      </p>
      <div class="row">
        <el-button data-d1="library-share-back" @click="backToEdit">返回编辑</el-button>
        <el-button type="primary" data-d1="library-share-use-saved" @click="useSaved">
          继续使用最近保存的内容
        </el-button>
      </div>
    </div>

    <div v-else class="library-share-body">
      <el-alert
        v-if="errorText"
        type="error"
        :closable="false"
        class="section"
        data-d1="library-share-error"
        :title="errorText"
      />
      <p class="muted">
        只发布下方勾选、预览过的栏目；反思、今日活动状况、原始教案、班级、日期、儿童资料、照片、本地标识和 AI 对话都留在本机。
      </p>

      <div class="field-grid">
        <div class="field">
          <label>标题</label>
          <el-input
            v-model="title"
            maxlength="100"
            show-word-limit
            data-d1="library-share-title"
            @input="onTitleInput"
            placeholder="例如：科学：磁铁能吸什么"
          />
        </div>
        <div class="field">
          <label>适用年级</label>
          <el-select v-model="ageBand" data-d1="library-share-grade">
            <el-option
              v-for="(label, value) in LIBRARY_GRADE_LABELS"
              :key="value"
              :label="label"
              :value="value"
            />
          </el-select>
        </div>
      </div>
      <div class="field">
        <label>摘要（选填）</label>
        <el-input
          v-model="summary"
          type="textarea"
          :rows="2"
          maxlength="500"
          show-word-limit
          data-d1="library-share-summary"
        />
      </div>
      <div class="field-grid">
        <div class="field">
          <label>标签（选填，用顿号或逗号分隔）</label>
          <el-input v-model="tagsText" data-d1="library-share-tags" placeholder="科学、合作、材料" />
        </div>
        <div class="field">
          <label>教学提示（选填）</label>
          <el-input v-model="teachingTip" data-d1="library-share-tip" type="textarea" :rows="2" maxlength="1000" />
        </div>
      </div>

      <h4>选择要分享的栏目</h4>
      <p class="muted">请勾选要分享的栏目；默认不选择。只有有内容的栏目可以勾选，未勾选的栏目不会提交。</p>
      <div class="library-share-section-picks">
        <div v-for="section in sections" :key="section.code" class="library-share-pick">
          <el-checkbox
            v-model="section.enabled"
            :disabled="!librarySectionHasContent(section.code, section.content)"
            :data-d1="`library-share-section-${section.code}`"
            @change="onSectionToggle"
          >
            {{ section.label }}
          </el-checkbox>
          <span v-if="!librarySectionHasContent(section.code, section.content)" class="muted">
            （本栏暂无内容）
          </span>
        </div>
      </div>

      <template v-if="enabledSections.length">
        <h4>发布预览（可编辑、去名或删减文字）</h4>
        <div class="library-redact-row">
          <el-input
            v-model="redactNamesText"
            placeholder="需要去掉的姓名，用顿号或换行分隔"
            data-d1="library-share-redact-names"
          />
          <el-button data-d1="library-share-redact" @click="redactAll">去名</el-button>
          <span class="muted">去名会把所选姓名替换为“某某”，请继续核对。</span>
        </div>

        <div
          v-for="section in enabledSections"
          :key="section.code"
          class="library-share-block"
          :data-d1="`library-share-preview-${section.code}`"
        >
          <h5>{{ section.label }}</h5>

          <template v-if="section.code === 'morning_games' || section.code === 'post_group_games'">
            <div
              v-for="(group, gi) in groups(section)"
              :key="gi"
              class="library-share-group"
            >
              <div class="library-share-group-head">
                <el-select
                  v-if="section.code === 'morning_games'"
                  v-model="group.group_kind"
                  size="small"
                >
                  <el-option label="集体游戏组" value="collective" />
                  <el-option label="自主游戏组（自选）" value="free_choice" />
                </el-select>
                <el-select
                  v-else
                  v-model="group.context_kind"
                  size="small"
                >
                  <el-option label="室内区域" value="area" />
                  <el-option label="户外" value="outdoor" />
                  <el-option label="专用室" value="special_room" />
                </el-select>
                <el-input
                  v-if="section.code === 'post_group_games'"
                  v-model="group.area"
                  size="small"
                  placeholder="两个区域，用顿号分隔"
                />
                <el-button size="small" text type="danger" @click="removeGroup(section, gi)">
                  删除该组
                </el-button>
              </div>
              <div
                v-for="(game, ggi) in group.games"
                :key="ggi"
                class="library-share-game"
              >
                <el-input v-model="game.name" size="small" placeholder="游戏名称" />
                <el-button size="small" text type="danger" @click="removeGame(section, group, ggi)">
                  删除
                </el-button>
              </div>
              <el-button size="small" @click="addGame(section, group)">添加游戏</el-button>
              <div class="field-grid">
                <div v-for="field in groupFields(section)" :key="field.key" class="field">
                  <label>{{ field.label }}</label>
                  <el-input
                    v-model="group[field.key]"
                    :type="field.rows ? 'textarea' : 'text'"
                    :rows="field.rows"
                  />
                </div>
              </div>
            </div>
            <p v-if="!groups(section).length" class="muted">（本栏没有组，将不发布）</p>
          </template>

          <template v-else-if="section.code === 'afternoon_outdoor'">
            <div class="field">
              <label>区域名称</label>
              <el-input v-model="asObject(section).area" placeholder="两个户外区域，用顿号分隔" />
            </div>
            <div v-for="(game, ggi) in gamesOf(section.content)" :key="ggi" class="library-share-game">
              <el-input v-model="game.name" size="small" placeholder="游戏名称" />
              <el-button size="small" text type="danger" @click="removeGame(section, section.content, ggi)">
                删除
              </el-button>
            </div>
            <el-button size="small" @click="addGame(section, section.content)">添加游戏</el-button>
            <div class="field-grid">
              <div v-for="field in objectFields(section)" :key="field.key" class="field">
                <label>{{ field.label }}</label>
                <el-input
                  v-model="asObject(section)[field.key]"
                  :type="field.rows ? 'textarea' : 'text'"
                  :rows="field.rows"
                />
              </div>
            </div>
          </template>

          <template v-else>
            <div class="field-grid">
              <div v-for="field in objectFields(section)" :key="field.key" class="field">
                <label>{{ field.label }}</label>
                <el-input
                  v-model="asObject(section)[field.key]"
                  :type="field.rows ? 'textarea' : 'text'"
                  :rows="field.rows"
                />
              </div>
            </div>
          </template>
        </div>
      </template>
      <p v-else class="muted">请先勾选至少一个有内容的栏目才能发布。</p>
      <p v-if="kindLabel" class="muted">{{ kindLabel }}</p>
    </div>

    <template #footer>
      <div class="row">
        <el-button data-d1="library-share-cancel" :disabled="busy" @click="onUpdate(false)">
          取消
        </el-button>
        <el-button
          v-if="!showSavedWarning"
          type="primary"
          :loading="busy"
          :disabled="!canPublish"
          data-d1="library-share-publish"
          @click="publish"
        >
          {{ props.mode === 'update' ? '发布下一版本' : '分享到园本活动库' }}
        </el-button>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.library-share-body {
  max-height: 68vh;
  overflow: auto;
  padding-right: 4px;
}
.library-share-warning {
  display: grid;
  gap: 12px;
}
.library-share-section-picks {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 18px;
  margin-bottom: 12px;
}
.library-share-pick {
  display: flex;
  align-items: center;
  gap: 4px;
}
.library-share-block {
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 8px;
  padding: 12px;
  margin-bottom: 12px;
}
.library-share-group {
  border: 1px dashed var(--el-border-color);
  border-radius: 6px;
  padding: 10px;
  margin-bottom: 10px;
}
.library-share-group-head,
.library-share-game,
.library-redact-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}
.library-redact-row {
  flex-wrap: wrap;
}
.library-share-game :deep(.el-input) {
  max-width: 280px;
}
.field-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 8px 12px;
}
.field {
  display: grid;
  gap: 4px;
  margin-bottom: 8px;
}
.row {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
.muted {
  color: var(--el-text-color-secondary);
}
.section {
  margin-bottom: 10px;
}
</style>
