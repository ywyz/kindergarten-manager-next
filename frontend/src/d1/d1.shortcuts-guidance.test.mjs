/**
 * 2026-11-30 teacher shortcuts, dynamic guidance and clear-current-content.
 *
 * Pure source/compile checks plus real Vue SFC compilation. No DOM, network,
 * database, real teacher data or external service is involved.
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'

const d1Dir = path.dirname(fileURLToPath(import.meta.url))
let passed = 0
function ok(name) {
  passed += 1
  console.log(`  ok - ${name}`)
}
function read(relative) {
  return fs.readFileSync(path.join(d1Dir, relative), 'utf8')
}

const app = read('App.vue')
assert.match(app, /function onShortcutKeydown\(event: KeyboardEvent\)/)
assert.match(app, /event\.key\.toLowerCase\(\)/)
assert.match(app, /event\.preventDefault\(\)/)
assert.match(app, /isEditableShortcutTarget\(event\.target\)/)
assert.match(app, /kgm-request-save/)
assert.match(app, /kgm-request-undo/)
assert.match(app, /window\.addEventListener\('keydown', onShortcutKeydown, true\)/)
assert.match(app, /window\.removeEventListener\('keydown', onShortcutKeydown, true\)/)
assert.match(app, /Ctrl\+Z|native undo/, 'text undo is left to the browser/IME')
ok('App registers one save/undo shortcut dispatcher, prevents browser Save Page and never steals text undo')

const guidanceFile = path.join(d1Dir, 'views', 'GuidanceOverlay.vue')
const guidanceSource = fs.readFileSync(guidanceFile, 'utf8')
const parsed = parse(guidanceSource, { filename: guidanceFile })
assert.equal(parsed.errors.length, 0, 'GuidanceOverlay parses')
assert.ok(parsed.descriptor.template, 'GuidanceOverlay has a template')
const script = compileScript(parsed.descriptor, { id: 'guidance-overlay' })
const template = compileTemplate({
  source: parsed.descriptor.template.content,
  filename: guidanceFile,
  id: 'guidance-overlay',
  compilerOptions: { mode: 'function', bindingMetadata: script.bindings },
})
assert.deepEqual(template.errors, [], 'GuidanceOverlay template compiles')
for (const page of [
  'setup',
  'workbench-home',
  'workbench-daily',
  'workbench-todos',
  'editor',
  'weekly-plans',
  'weekly-editor',
  'observations',
  'curriculum-plans',
  'listening-records',
  'settings',
  'settings-collaboration',
  'observation-editor',
  'curriculum-editor',
  'listening-editor',
]) {
  assert.match(guidanceSource, new RegExp(`['"]?${page.replace('-', '\\-')}['"]?\\s*:`), `${page} has its own guided steps`)
}
for (const marker of [
  'data-d1="guidance-overlay"',
  'data-d1="guidance-next"',
  'data-d1="guidance-previous"',
  'data-d1="guidance-skip"',
  'data-d1="guidance-replay"',
  'MutationObserver',
  'selectorExists',
]) {
  assert.ok(guidanceSource.includes(marker), `guidance keeps ${marker}`)
}
assert.match(guidanceSource, /childList: true, subtree: true/)
assert.match(guidanceSource, /emit\('auto-seen'\)/)
assert.match(guidanceSource, /autoAnnounced/)
assert.doesNotMatch(guidanceSource, /localStorage/, 'guidance authority is not browser storage')
assert.match(guidanceSource, /if \(now < interactionUntil\)[\s\S]{0,500}scheduleRefresh\(interactionUntil - now/)
assert.match(guidanceSource, /watch\(pageKey, \(\) => \{[\s\S]{0,260}interactionUntil = 0/)
ok('dynamic guidance covers setup/workbench/todo/daily/weekly/observation/curriculum/listening with skip and replay')

const daily = read('views/EditorView.vue')
assert.match(daily, /data-d1="clear-current-plan"/)
assert.match(daily, /data-d1="clear-current-confirm"/)
assert.match(daily, /async function clearCurrentPlan/)
assert.match(daily, /data-d1="daily-share-toggle"/)
assert.match(daily, /libraryApi\.autoShare\(/)
assert.match(daily, /autoShareUnavailable/)
assert.match(daily, /本次分享暂时未同步/)
assert.equal(daily.includes('autoShareEndpointMissing'), false, 'no silent create/update fallback')
assert.equal(daily.includes('autoSharedActivity'), false)
assert.equal(daily.includes('daily-share-consent'), false, 'no first-open blocking consent dialog')
assert.match(daily, /candidateInline\.value = candidateDirectAdopt\.value && !!inlineTarget/)
assert.equal(daily.includes('rail-accept-split-adapt'), false, 'obsolete rail accept-split-adapt control is removed')
assert.equal(daily.includes('split-adapt-inline'), false, 'obsolete split-adapt-inline element is removed')
assert.match(daily, /data-d1="read-group-process"/)
assert.match(guidanceSource, /target: '\[data-d1="read-group-process"\]'/)
ok('daily editor: direct candidate inline, auto-share toggle, clear-current and no blocking first-open consent')

const weekly = read('views/WeeklyPlanEditorView.vue')
assert.match(weekly, /data-d1="weekly-clear-current"/)
assert.match(weekly, /async function clearCurrentWeekly/)
assert.match(weekly, /scheduleDraftAutoSave/)
assert.match(weekly, /weekly-materials-input/)
assert.match(weekly, /weekly-column-input-/)
assert.match(weekly, /weekly-game-input-/)
assert.match(weekly, /weekly-focus-input-/)
assert.equal(weekly.includes('maxlength="200"'), false)
assert.equal(weekly.includes('maxlength="500"'), false)
assert.match(weekly, /activeSection !== 'overview'/)
ok('weekly editor: in-place game/focus/column/material edit, auto-save, no overview edit button, no old maxlength')

const curriculum = read('views/CurriculumEditorView.vue')
assert.match(curriculum, /scheduleCurriculumAutoSave/)
assert.match(curriculum, /data-d1="curriculum-clear-content"/)
assert.match(curriculum, /async function clearCurrentCurriculum/)
const listening = read('views/ListeningEditorView.vue')
assert.match(listening, /scheduleListeningAutoSave/)
assert.match(listening, /data-d1="listening-clear-content"/)
assert.match(listening, /async function clearCurrentListening/)
const observation = read('views/ObservationEditorView.vue')
assert.match(observation, /data-d1="obs-clear-content"/)
assert.match(observation, /data-d1="obs-goal-read"[^>]*@click="editInlineBody\('goal'\)"/)
assert.match(observation, /data-d1="obs-goal-inline"/)
assert.match(observation, /finishInlineBody[\s\S]{0,240}saveCurrent\('auto'\)/)
assert.match(observation, /photos\.value = \[\]/, 'clear removes this draft photo references without deleting files')
assert.match(curriculum, /data-d1="curriculum-read-lesson-original"[^>]*@click="editInlineCurriculumField\('lesson_original'\)"/)
assert.match(curriculum, /data-d1="curriculum-inline-lesson_original"/)
assert.match(curriculum, /finishInlineCurriculumField[\s\S]{0,300}saveCurrent\(false\)/)
for (const field of ['goals_original', 'goals_adjustment', 'preparation_original', 'preparation_adjustment', 'process_original', 'process_adjustment', 'reason', 'lesson_revised']) {
  assert.match(curriculum, new RegExp(`curriculum-inline-${field}`), `${field} is directly editable`)
}
assert.match(observation, /data-d1="obs-environment-inline"/)
assert.match(observation, /data-d1="obs-support-inline"/)
assert.match(observation, /obs-eval-inline-/)
assert.match(listening, /data-d1="listening-read-goal"[^>]*@click="editInlineListening\('goal'\)"/)
assert.match(listening, /data-d1="listening-goal-inline"/)
assert.match(listening, /listening-group-inline-\$\{/)
assert.match(listening, /data-d1="listening-overall-inline"/)
assert.match(listening, /data-d1="listening-support-inline"/)
assert.match(listening, /finishInlineListening[\s\S]{0,300}session\.saveCurrent\(\)/)
assert.match(listening, /session\.removePhoto\(item\.groupId, item\.domain\)/, 'clear removes this draft photo references without deleting files')
assert.match(observation, /async function clearCurrentObservation/)
ok('three non-daily/weekly editors expose auto-save and a confirmed clear-current action')

console.log(`shortcuts-guidance: ${passed} checks passed`)
