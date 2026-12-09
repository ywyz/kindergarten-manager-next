/**
 * 2026-12-01 desktop feedback regression.
 *
 * Covers the teacher-facing contracts that are easy to regress while wiring
 * automatic adoption into the existing editors:
 * - reflection starts from one teacher sentence, fills the day reflection and
 *   is saved by the normal guarded save path;
 * - observation, listening, curriculum and the daily split/adapt flows adopt
 *   the exact task they started, while record switches and mid-generation edits
 *   keep the newer draft;
 * - the real record pages keep their left section column, wide middle body and
 *   right action rail, including their narrow-screen stacking.
 *
 * Behavioural tests remain in d1.reflection27, d1.listening-ai-ui,
 * d1.curriculum and d1.observation. This file checks the source/template
 * contracts and compiles every touched SFC.
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'

const d1Dir = path.dirname(fileURLToPath(import.meta.url))
const read = (relative) => fs.readFileSync(path.join(d1Dir, relative), 'utf8')

let passed = 0
function ok(name) {
  passed += 1
  console.log(`  ok - ${name}`)
}

const files = {
  daily: read('views/EditorView.vue'),
  observation: read('views/ObservationEditorView.vue'),
  listeningPanel: read('components/ListeningAiPanel.vue'),
  directional: read('components/DirectionalRevisionDialog.vue'),
  listeningEditor: read('views/ListeningEditorView.vue'),
  curriculumDialog: read('views/CurriculumAiDialog.vue'),
  curriculumEditor: read('views/CurriculumEditorView.vue'),
  observationsList: read('views/ObservationsView.vue'),
  listeningList: read('views/ListeningRecordsView.vue'),
  curriculumList: read('views/CurriculumPlansView.vue'),
  workbench: read('views/WorkbenchView.vue'),
  workbenchTodos: read('views/WorkbenchTodoPanel.vue'),
  settings: read('views/SettingsView.vue'),
  collaboration: read('views/CollaborationPanel.vue'),
}

for (const [label, source] of Object.entries(files)) {
  const parsed = parse(source, { filename: `${label}.vue` })
  assert.equal(parsed.errors.length, 0, `${label} parses`)
  const script = compileScript(parsed.descriptor, { id: label })
  const template = compileTemplate({
    source: parsed.descriptor.template.content,
    filename: `${label}.vue`,
    id: label,
    compilerOptions: { mode: 'function', bindingMetadata: script.bindings },
  })
  assert.deepEqual(template.errors, [], `${label} template compiles`)
}
ok('all touched desktop SFCs parse and compile')

// -- daily reflection: one sentence -> save -> switch to the reflection -------
{
  const source = files.daily
  assert.match(source, /const reflectionMissingBoard = computed/)
  assert.match(source, /const reflectionGateReady = computed/)
  assert.match(source, /reflectionGateReady\.value/)
  assert.match(source, /layoutDraft\.value\.materials\.trim\(\) !== ''/)
  assert.match(source, /今日活动情况或调整设想（一句话即可/)
  assert.match(source, /请先写一句今日活动情况或调整设想/)
  const fillStart = source.indexOf('async function fillReflectionResult')
  const fillBlock = source.slice(
    fillStart,
    source.indexOf('async function fillPendingReflection', fillStart),
  )
  assert.match(fillBlock, /focusLayoutSection\('reflection'\)/)
  assert.match(fillBlock, /await saveCurrent\(\)/)
  assert.match(fillBlock, /反思已生成并保存到今日一日反思/)
  ok('daily reflection keeps the activity context, accepts one sentence, switches to reflection and saves')
}

// -- daily AI: other activities, split/adapt and targeted adapt fill drafts --
{
  const source = files.daily
  assert.match(source, /applyOtherGeneratedCandidate/)
  assert.match(source, /function onOtherGenerated/)
  assert.match(source, /fillGenericAdaptCandidate/)
  assert.match(source, /const genericAdaptAuto = ref</)
  assert.match(source, /genericAdaptAuto\.value = \{[\s\S]*?taskId: task\.id/)
  assert.doesNotMatch(source, /splitAutoAdoptHandled/)
  const adaptStart = source.indexOf('async function onAdaptUpdated')
  const adaptEnd = source.indexOf('async function querySplitAdaptTask', adaptStart)
  const adaptBlock = source.slice(adaptStart, adaptEnd)
  assert.doesNotMatch(
    adaptBlock,
    /adoptSplitAdaptInline\(\)/,
    'a generated split/adapt result is never adopted silently',
  )
  assert.match(source, /data-d1="split-adapt-accept"/)
  assert.match(source, /同意修改/)
  assert.match(
    source,
    /const task = await aiTaskPanelRef\.value\?\.trigger\?\.\('daily_process_adapt'/,
    'targeted adapt pins the exact accepted task before auto fill',
  )
  assert.match(
    source,
    /contentProjection\(form\.value\) === origin\.content/,
    'a mid-generation edit is not overwritten',
  )
  ok('daily other activities, split/adapt and targeted modifications enter the correct draft')
}

// -- observation: auto-adopt only for this task and unchanged draft ---------
{
  const source = files.observation
  assert.match(source, /interface AiAutoAdoptOrigin/)
  assert.match(source, /const aiAutoAdoptOrigin = ref/)
  assert.match(source, /async function autoAdoptSucceededTask/)
  assert.match(source, /origin\.observationId/)
  assert.match(source, /epoch\.value === origin\.epoch/)
  assert.match(source, /current\.value\.revision === origin\.revision/)
  assert.match(source, /current\.value\.payload_hash === origin\.hash/)
  assert.match(source, /!needsSave\.value/)
  assert.match(source, /preview\.requires_review_decision/)
  assert.doesNotMatch(source, /if \(detail\.review_warning\)/)
  assert.match(source, /autoAdoptNotice/)
  assert.match(source, /AI 拟写，待教师核对/)
  assert.match(source, /const autoAdoption = await autoAdoptSucceededTask\(task\)/)
  assert.match(
    source,
    /autoAdoption === 'none'/,
    'only a locally accepted task opens candidates; history remains read-only',
  )
  ok('observation success adopts with record, revision, edit and warning guards')
}

// -- listening: auto-adopt exact task and keep AI provenance visible ---------
{
  const source = files.listeningPanel
  assert.match(source, /interface ListeningAutoAdoptOrigin/)
  assert.match(source, /const autoAdoptOrigin = ref/)
  assert.match(source, /async function maybeAutoAdoptCandidate/)
  assert.match(source, /origin\.recordId !== props\.recordId/)
  assert.match(source, /origin\.domain !== props\.domain/)
  assert.match(source, /props\.revision !== origin\.revision/)
  assert.match(source, /JSON\.stringify\(currentFormSnapshot\(origin\.domain\)\) !== origin\.formKey/)
  assert.match(source, /candidateProvenanceNotice/)
  assert.match(source, /provenance:ai_draft/)
  assert.match(source, /autoAdoptTargets/)
  assert.match(source, /await maybeAutoAdoptCandidate\(taskId, envelope\)/)
  assert.match(
    source,
    /provenanceNotice[\s\S]{0,120}adoptedMessage\.value/,
    'the AI-draft provenance stays visible beside the auto-adopted result',
  )
  assert.doesNotMatch(source, /candidateUsesUnobservedDraft/)
  ok('listening adopts its own task and keeps AI provenance visible')
}

// -- shared directional revision: success enters the current draft -----------
{
  const source = files.directional
  assert.match(source, /const autoApplyTaskId = ref/)
  assert.match(source, /function scheduleAutoApply/)
  assert.match(source, /autoApplyTaskId\.value = result\.id/)
  assert.match(source, /stale\.value/)
  assert.match(source, /props\.applyAdoption/)
  assert.match(source, /修改建议已生成并自动带入当前草稿/)
  assert.match(source, /if \(unmounted \|\| autoApplyTaskId\.value !== result\.id\) return/)
  ok('shared directional revision auto-applies and keeps stale/record guards')
}

// -- curriculum: successful candidate enters the draft without preview step --
{
  const source = files.curriculumDialog
  assert.match(source, /const autoAdoptTaskId = ref/)
  assert.match(source, /function scheduleCandidateAutoAdopt/)
  assert.match(source, /autoAdoptTaskId\.value = result\.id/)
  assert.match(source, /if \(autoAdoptTaskId\.value !== result\.id\) return/)
  assert.match(source, /snapshotStillCurrent\(candidateSnapshot\.value\)/)
  assert.match(source, /adoptCandidate\('both'\)/)
  assert.match(source, /adoptCandidate\('patch'\)/)
  assert.match(source, /正在自动带入当前草稿；无需预览确认/)
  assert.match(
    source,
    /function adoptCandidate\(mode: CurriculumAiAdoptMode\): void \{\s*\n\s*\/\/ An explicit click always wins/,
    'a manual click cancels the pending auto fill',
  )
  ok('curriculum applies its own successful candidate and keeps stale snapshots')
}

// -- real three-part layout in the record editors ----------------------------
{
  const daily = files.daily
  assert.match(daily, /class="editor-layout"/)
  assert.match(daily, /class="editor-main"/)
  assert.match(daily, /class="daily-book"/)
  assert.match(daily, /class="daily-nav"/)
  assert.match(daily, /<Teleport[\s\S]*?navigationTarget \|\| 'body'/)
  assert.match(daily, /class="editor-actions-rail"/)
  assert.match(daily, /grid-template-columns: minmax\(0, 1fr\) 210px/)
  assert.match(daily, /\.editor-actions-rail\s*\{[\s\S]*?order: -1/)
  assert.match(daily, /grid-template-columns: clamp\(150px, 34vw, 190px\) minmax\(0, 1fr\)/)

  const observation = files.observation
  assert.match(observation, /class="section-jumps"/)
  assert.match(observation, /class="obs-detail"/)
  assert.match(observation, /class="read-sheet"/)
  assert.match(observation, /<aside class="ops-rail"/)
  assert.match(observation, /grid-template-columns: minmax\(0, 1fr\) 280px/)
  assert.match(observation, /data-d1="obs-page-actions"/)
  assert.match(observation, /@media \(max-width: 1050px\)[\s\S]*?\.obs-detail\s*\{[\s\S]*?grid-template-columns: minmax\(0, 1fr\)/)

  const listening = files.listeningEditor
  assert.match(listening, /class="listening-body-layout"/)
  assert.match(listening, /class="listening-domain-nav"/)
  assert.match(listening, /class="listening-workspace"/)
  assert.match(listening, /class="listening-sheet"/)
  assert.match(listening, /class="listening-rail"/)
  assert.match(listening, /rail-card section-nav/)
  assert.match(listening, /data-d1="listening-page-actions"/)
  assert.ok(
    listening.indexOf('data-d1="listening-section-nav"')
      < listening.indexOf('class="listening-content"'),
    'section navigation stays in the left chapter column, not the right rail',
  )
  assert.match(
    listening,
    /\.listening-body-layout\.has-local-navigation\s*\{[\s\S]*?grid-template-columns: minmax\(132px, 176px\) minmax\(0, 1fr\)/,
  )
  assert.match(
    listening,
    /\.listening-workspace\s*\{[\s\S]*?grid-template-columns: minmax\(0, 1fr\) minmax\(240px, 280px\)/,
  )

  const curriculum = files.curriculumEditor
  assert.match(curriculum, /class="curriculum-layout"/)
  assert.match(curriculum, /class="curriculum-sections"/)
  assert.match(curriculum, /class="curriculum-main-grid"/)
  assert.match(curriculum, /class="block curriculum-rail"/)
  assert.match(curriculum, /data-d1="curriculum-page-actions"/)
  assert.match(
    curriculum,
    /\.curriculum-main-grid\s*\{[\s\S]*?grid-template-columns: minmax\(0, 1fr\) minmax\(240px, 280px\)/,
  )

  assert.match(curriculum, /data-d1="curriculum-inline-wide"/)
  assert.match(curriculum, /data-d1="curriculum-inline-reference"/)
  assert.match(curriculum, /data-d1="curriculum-inline-wide-input"/)
  assert.match(curriculum, /curriculum-native-select/)
  assert.match(curriculum, /data-d1\^="curriculum-inline-"/)

  assert.match(listening, /is-editing-text/)
  assert.match(
    listening,
    /\.group-reading-layout\.is-editing-text \.group-text-panel\s*\{[\s\S]*?flex-basis:\s*100%/,
  )

  assert.match(files.observationsList, /data-d1="observations-layout"/)
  assert.match(files.observationsList, /data-d1="observations-page-rail"/)
  assert.match(
    files.observationsList,
    /observations-page-rail[\s\S]{0,2500}data-d1="obs-create"/,
  )
  assert.match(files.listeningList, /data-d1="listening-list-layout"/)
  assert.match(files.listeningList, /data-d1="listening-list-page-rail"/)
  assert.match(
    files.listeningList,
    /listening-list-page-rail[\s\S]{0,2500}data-d1="listening-create"/,
  )
  assert.match(files.curriculumList, /data-d1="curriculum-list-layout"/)
  assert.match(files.curriculumList, /data-d1="curriculum-list-page-rail"/)
  assert.match(
    files.curriculumList,
    /curriculum-list-page-rail[\s\S]{0,2500}data-d1="curriculum-create"/,
  )
  assert.match(files.workbench, /data-d1="workbench-home-page-rail"/)
  assert.match(
    files.workbench,
    /workbench-home-page-rail[\s\S]{0,1200}data-d1="workbench-open-feedback"/,
  )
  assert.match(files.workbench, /data-d1="workbench-daily-page-rail"/)
  assert.match(
    files.workbench,
    /workbench-daily-page-rail[\s\S]{0,1200}data-d1="term-all"/,
  )
  assert.match(files.workbenchTodos, /data-d1="todos-page-layout"/)
  assert.match(files.workbenchTodos, /data-d1="todos-page-rail"/)
  assert.match(
    files.workbenchTodos,
    /todos-page-rail[\s\S]{0,1600}data-d1="todo-new"/,
  )

  assert.match(files.settings, /class="kgm-page-nav"/)
  assert.match(files.settings, /class="kgm-page-layout"/)
  assert.match(files.settings, /class="kgm-page-rail"/)
  assert.match(files.collaboration, /class="kgm-page-layout"/)
  assert.match(files.collaboration, /class="kgm-page-rail"/)
  ok('daily, observation, listening, curriculum and shared pages keep real left/middle/right regions')
}

console.log(`desktop-feedback-20261201: ${passed} checks passed`)
