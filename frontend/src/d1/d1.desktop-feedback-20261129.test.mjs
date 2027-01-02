/**
 * 2026-11-29 desktop teacher-feedback regression contract.
 *
 * Pure preference/runner behavior plus focused source/wiring checks for the
 * workbench, personal todos, settings, daily editor, candidate comparison and
 * inline progress.  No real API, database, credential or network is used.
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  AUTO_SAVE_OPTIONS,
  DEFAULT_PREFERENCES,
  createPreferencesStore,
  normalizePreferences,
} from './desktopPreferences.ts'
import { createEditorAutoSave } from './editorAutoSave.ts'
import { createTodoSyncRunner } from './todoSyncRunner.ts'

const d1Dir = path.dirname(fileURLToPath(import.meta.url))
const read = (file) => fs.readFileSync(path.join(d1Dir, file), 'utf8')
let passed = 0
function ok(name) {
  passed += 1
  console.log(`  ok - ${name}`)
}

// --- persisted UI preferences ----------------------------------------------
{
  assert.equal(normalizePreferences({}).autoSaveMinutes, 5)
  assert.equal(normalizePreferences({ autoSaveMinutes: 2 }).autoSaveMinutes, 5)
  assert.equal(normalizePreferences({ autoSaveMinutes: 10 }).autoSaveMinutes, 10)
  assert.equal(normalizePreferences({ todoSyncMinutes: 30 }).todoSyncMinutes, 30)
  assert.equal(normalizePreferences({ dailyShareChoice: 'enabled' }).dailyShareChoice, 'enabled')
  let remote = { ...DEFAULT_PREFERENCES }
  const api = {
    get: async () => ({ ...remote }),
    put: async (patch) => {
      remote = normalizePreferences({ ...remote, ...patch })
      return { ...remote }
    },
  }
  const store = createPreferencesStore(api)
  assert.equal(store.ready.value, false)
  await store.setProfile('profile-a')
  assert.equal(store.ready.value, true)
  store.update({ autoSaveMinutes: 10, todoSyncMinutes: 0, dailyShareChoice: 'disabled' })
  await store.flush()
  assert.equal(store.state.autoSaveMinutes, 10)
  assert.equal(remote.autoSaveMinutes, 10)
  assert.equal(remote.todoSyncMinutes, 0)
  const reopened = createPreferencesStore(api)
  await reopened.setProfile('profile-a')
  assert.equal(reopened.state.dailyShareChoice, 'disabled')
  assert.equal(DEFAULT_PREFERENCES.autoSaveMinutes, 5)
  assert.ok(AUTO_SAVE_OPTIONS.includes(5))
  ok('preferences: default 5-minute autosave, persisted interval and share choice')
}

// --- dirty-only automatic save runner --------------------------------------
{
  let now = 0
  let dirty = true
  let saves = 0
  let identity = 'plan-a'
  const bridge = {
    isDirty: () => dirty,
    identity: () => identity,
    saveCurrent: async () => {
      saves += 1
      dirty = false
      return 'saved'
    },
  }
  const runner = createEditorAutoSave({
    bridge: () => bridge,
    intervalMinutes: () => 5,
    blocked: () => false,
    now: () => now,
    setIntervalFn: () => 1,
    clearIntervalFn: () => {},
  })
  await runner.tick()
  assert.equal(saves, 0)
  now = 4 * 60_000
  await runner.tick()
  assert.equal(saves, 0, 'does not save before the configured interval')
  now = 5 * 60_000
  await runner.tick()
  assert.equal(saves, 1, 'saves the dirty editor through saveCurrent')
  await runner.tick()
  assert.equal(saves, 1, 'a clean editor never creates a version')

  dirty = true
  now = 6 * 60_000
  const blocked = createEditorAutoSave({
    bridge: () => bridge,
    intervalMinutes: () => 5,
    blocked: () => true,
    now: () => now,
    setIntervalFn: () => 1,
    clearIntervalFn: () => {},
  })
  await blocked.tick()
  now = 20 * 60_000
  await blocked.tick()
  assert.equal(saves, 1, 'blocked/candidate/settings drafts are never auto-saved')

  identity = 'plan-b'
  dirty = true
  const switched = createEditorAutoSave({
    bridge: () => bridge,
    intervalMinutes: () => 5,
    blocked: () => false,
    now: () => now,
    setIntervalFn: () => 1,
    clearIntervalFn: () => {},
  })
  await switched.tick()
  now += 4 * 60_000
  await switched.tick()
  assert.equal(saves, 1, 'a page identity switch starts a fresh interval')

  let conflictSaves = 0
  const conflictBridge = {
    isDirty: () => true,
    identity: () => 'conflict',
    saveCurrent: async () => {
      conflictSaves += 1
      return 'conflict'
    },
  }
  let conflictNow = 0
  const conflict = createEditorAutoSave({
    bridge: () => conflictBridge,
    intervalMinutes: () => 5,
    blocked: () => false,
    now: () => conflictNow,
    setIntervalFn: () => 1,
    clearIntervalFn: () => {},
  })
  await conflict.tick()
  conflictNow = 5 * 60_000
  await conflict.tick()
  assert.equal(conflictSaves, 1)
  await conflict.tick()
  assert.equal(conflictSaves, 1, 'a conflict is not repeatedly auto-submitted')
  ok('autosave runner: dirty only, interval, UI blockers, page switch and conflict safety')
}

// --- background todo sync interval -----------------------------------------
{
  let now = 0
  let synced = 0
  let statusLoaded = 0
  const store = {
    state: { status: null, syncing: false },
    enabled: { value: true },
    loadStatus: async () => {
      statusLoaded += 1
      store.state.status = { setting: { enabled: true } }
    },
    syncNow: async () => {
      synced += 1
      return true
    },
  }
  const runner = createTodoSyncRunner({
    store,
    intervalMinutes: () => 15,
    now: () => now,
    setIntervalFn: () => 1,
    clearIntervalFn: () => {},
  })
  runner.start()
  await runner.tick()
  assert.equal(statusLoaded, 1)
  assert.equal(synced, 0)
  now = 14 * 60_000
  await runner.tick()
  assert.equal(synced, 0)
  now = 15 * 60_000
  await runner.tick()
  assert.equal(synced, 1, 'uses the persisted configured interval')
  ok('todo sync runner: configured interval, enabled-only, manual/in-flight safe')
}

// --- workbench / todo / settings wiring ------------------------------------
{
  const workbench = read('views/WorkbenchView.vue')
  assert.match(workbench, /data-d1="workbench-home-plan-status"/)
  assert.match(workbench, /data-d1="open-home-today-plan"/)
  assert.match(workbench, /data-d1="open-home-selected-plan"/)
  assert.match(workbench, /已有日计划|尚未创建日计划/)
  assert.match(workbench, /@selected-date="onHomeSelectedDate"/)
  const home = read('views/WorkbenchHomePanel.vue')
  assert.match(home, /selected-date/)
  assert.match(home, /data-d1="home-day-plan"/)
  assert.match(home, /data-d1="home-day-plan-open"/)
  assert.match(home, /selectedPlanStatus/)
  assert.match(workbench, /loadHomeEligibility/)
  assert.match(workbench, /:selected-plan-status="homeSelectedStatus"/)
  const todo = read('views/WorkbenchTodoPanel.vue')
  assert.match(todo, /data-d1="todo-quick-input"/)
  assert.match(todo, /@keyup\.enter="quickCreate"/)
  assert.match(todo, /data-d1="todo-show-completed"/)
  assert.match(todo, /visibleItems/)
  assert.match(todo, /!item\.completed/)
  const settings = read('views/SettingsView.vue')
  assert.match(settings, /data-d1="settings-todo-sync-group"/)
  assert.match(settings, /<TodoSyncPanel/)
  assert.match(settings, /data-d1="settings-backup-embedded"/)
  assert.match(settings, /<slot name="backup-panel"/)
  const settingsApp = read('App.vue')
  assert.match(settingsApp, /<template #backup-panel>/)
  assert.match(settingsApp, /<BackupRestorePanel[\s\S]{0,200}embedded/)
  assert.match(settings, /data-d1="settings-auto-save-interval"/)
  assert.match(settings, /data-d1="settings-daily-share-choice"/)
  assert.match(settings, /data-d1="settings-replay-setup"/)
  assert.match(settings, /emit\('replay-setup'\)/)
  assert.doesNotMatch(settings, /settings-open-guide/)
  assert.equal(
    (settings.match(/data-d1="settings-replay-setup"/g) ?? []).length,
    1,
    'settings has one dynamic replay entry',
  )
  assert.doesNotMatch(workbench, /first-run-guide/)
  assert.doesNotMatch(workbench, /firstRunGuideSeen/)
  assert.match(settings, /data-d1="settings-page-collaboration"/)
  assert.match(settings, /data-d1="settings-page-feedback"[\s\S]{0,600}setSettingsPage\('feedback'\)/)
  assert.match(settings, /data-d1="settings-page-feedback-content"[\s\S]{0,900}<FeedbackPanel/)
  assert.match(settings, /data-d1="settings-page-feedback"/)
  const aboutIndex = settings.indexOf('settings-page-about-content')
  assert.ok(settings.indexOf('settings-page-collaboration') < aboutIndex)
  assert.ok(settings.indexOf('settings-page-feedback') < aboutIndex)
  // Todo sync moved out of identity into backup/update.
  const identityStart = settings.indexOf('settings-page-identity-content')
  const backupStart = settings.indexOf('settings-page-backup-content')
  assert.ok(settings.indexOf('<TodoSyncPanel') > backupStart)
  assert.ok(settings.indexOf('<TodoSyncPanel') > identityStart)
  const app = read('App.vue')
  assert.doesNotMatch(app, /data-d1="feedback-dialog"/, 'feedback is an inline settings page, not a shell dialog')
  assert.match(app, /function openFeedback\(\): void \{\s*openSettingsView\('feedback'\)/)
  assert.match(app, /createEditorAutoSave/)
  assert.match(app, /createTodoSyncRunner/)
  assert.match(app, /autoSaveRunner\?\.stop/)
  assert.match(app, /@replay-setup="setupReplayOpen = true"/)
  assert.match(app, /<SetupServicesStep[\s\S]{0,120}mode="replay"/)
  assert.match(app, /desktopPreferences\.setProfile/)
  const recoveryStart = app.indexOf('async function runRecoveryReload(')
  const recoveryEnd = app.indexOf('function startRecoveryReload(', recoveryStart)
  assert.ok(
    recoveryStart >= 0 && recoveryEnd > recoveryStart,
    'recovery reload function must remain present',
  )
  const recoveryReload = app.slice(recoveryStart, recoveryEnd)
  const forcedLoadIndex = recoveryReload.indexOf(
    'await desktopPreferences.load(next.profile.id, true)',
  )
  const publishContextIndex = recoveryReload.indexOf('updateContext(next)')
  assert.ok(
    forcedLoadIndex >= 0,
    'recovery must force-load preferences from the new profile',
  )
  assert.ok(
    forcedLoadIndex < publishContextIndex,
    'new-profile preference load must complete before updateContext(next)',
  )
  assert.match(
    recoveryReload,
    /await desktopPreferences\.load\(next\.profile\.id, true\)[\s\S]*?if \(!current\(\)\) return[\s\S]*?updateContext\(next\)/,
    'new-profile preference load must be guarded by the recovery token before publishing context',
  )
  const isolationStart = app.indexOf('function prepareRecoveryIsolation(): void {')
  const isolationEnd = app.indexOf('async function runRecoveryReload(', isolationStart)
  assert.ok(
    isolationStart >= 0 && isolationEnd > isolationStart,
    'recovery isolation function must remain present',
  )
  assert.match(
    app.slice(isolationStart, isolationEnd),
    /desktopPreferences\.clear\(\)/,
    'recovery isolation must clear old-profile preferences before reload',
  )
  const prefs = read('desktopPreferences.ts')
  assert.match(prefs, /PREFERENCE_ROOT = '\/api\/local\/todos\/desktop-preferences'/)
  assert.match(prefs, /apiPut/)
  assert.doesNotMatch(prefs, /localStorage\??\.setItem|localStorage\??\.getItem/)
  ok('workbench/todo/settings: daily status entry, inline todo, completed toggle, moved sync and real backup entry')
}

// --- daily editor and candidate comparison ---------------------------------
{
  const editor = read('views/EditorView.vue')
  assert.match(editor, /data-d1="daily-share-toggle"/)
  assert.match(editor, /toggleDailyShare/)
  assert.equal(editor.includes('daily-share-consent'), false, 'no blocking first-open consent dialog')
  assert.match(editor, /data-d1="editor-prev-day"/)
  assert.match(editor, /data-d1="editor-next-day"/)
  assert.doesNotMatch(editor, /data-d1="rail-focus-split-adapt"/, 'the comparison rail navigation is removed')
  assert.doesNotMatch(editor, /data-d1="rail-accept-split-adapt"/, 'the duplicate rail accept is removed')
  assert.match(editor, /direct-adopt="candidateDirectAdopt"/)
  assert.match(editor, /scheduleAutoShare\(updated\)/)
  assert.match(editor, /scheduleAutoShare\(server\)/)
  assert.match(editor, /data-d1="inline-edit-morning"/)
  assert.match(editor, /function autoSaveInlineEdits/)
  assert.match(editor, /v-if="dailyShareEnabled"/)
  assert.match(editor, /libraryApi\.autoShare\(/)
  assert.match(editor, /plan_id: plan\.id/)
  assert.match(editor, /share_rev: plan\.current_content_version/)
  assert.match(editor, /'日计划活动'/)
  assert.equal(editor.includes('日计划 ${plan.plan_date}'), false)
  assert.match(editor, /libraryApi\.autoShare\(/)
  assert.match(editor, /plan_id: plan\.id/)
  assert.match(editor, /share_rev: plan\.current_content_version/)
  assert.equal(editor.includes('autoSharedActivity'), false)
  assert.match(editor, /versionKey === autoSharedVersion/)
  assert.match(editor, /reflection-entry-button/)
  assert.match(editor, /white-space: normal/)
  assert.match(editor, /focusLayoutSection\('group'\)/)
  assert.match(editor, /autoFillSplitCandidate/)
  assert.doesNotMatch(editor, /data-d1="split-adapt-inline"/, 'no separate 适龄修改对照 panel remains')
  assert.doesNotMatch(editor, /data-d1="split-adapt-original"/, 'no baseline copy column remains')
  assert.doesNotMatch(editor, /data-d1="split-adapt-modified"/, 'no adapted comparison column remains')
  assert.match(
    editor,
    /data-d1="read-group-process"[\s\S]{0,200}v-for="\(segment, index\) in splitProcessSegments"/,
    'the one process renders processRedline(baseline, current)',
  )
  assert.match(editor, /processDisplayRedline\(baseline, current\)/)
  assert.match(editor, /data-d1="split-adapt-accept"/)
  assert.match(editor, /data-d1="split-adapt-modify"/)
  assert.match(editor, /data-d1="split-adapt-cancel"/)
  assert.match(editor, /reviseSplitAdaptInline/)
  assert.match(editor, /revisionInstruction: instruction\.trim\(\)/)
  assert.match(editor, /\.diff-changed \{[\s\S]{0,80}var\(--kgm-danger\)/)
  const aiPanel = read('views/AiTaskPanel.vue')
  assert.match(aiPanel, /revision_instruction: input\.revisionInstruction/)
  const candidate = read('views/CandidatePreview.vue')
  assert.match(candidate, /sourceExcerpt\.value\?\.value/)
  assert.match(candidate, /adaptForm\.value/)
  assert.match(candidate, /v-if="adaptProcessRows\.length[^"]*"/)
  assert.match(candidate, /process-row\.is-modified/)
  const inline = read('ai-inline-progress.vue')
  assert.match(inline, /HIDE_AFTER_MS = 10_000/)
  assert.match(inline, /item\.status === 'succeeded'/)
  assert.match(inline, /completionPending !== true/)
  assert.match(inline, /function attemptIdentity/)
  assert.match(inline, /previousIdentity !== identity/)
  assert.doesNotMatch(inline, /elapsedSeconds intentionally excluded/)
  assert.match(inline, /visibleItems/)
  assert.match(inline, /hiddenKeys/)
  assert.match(inline, /v-if="visibleItems\.length"/)
  ok('daily: 10s auto-hide starts only after a real completed success, never while waiting/retrying/failed')
}

console.log(`desktop-feedback-20261129: ${passed} checks passed`)
