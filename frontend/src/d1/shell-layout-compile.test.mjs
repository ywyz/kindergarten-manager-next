/**
 * Real @vue/compiler-sfc parse + template compile gate for every D-touched
 * SFC. This catches broken markup that vue-tsc may not report.
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'

const d1Dir = path.dirname(fileURLToPath(import.meta.url))
const files = [
  'App.vue',
  'views/WorkbenchView.vue',
  'views/WorkbenchTodoPanel.vue',
  'views/SettingsView.vue',
  'views/SetupView.vue',
  'views/SetupServicesStep.vue',
  'views/CollaborationPanel.vue',
  'views/BackupRestorePanel.vue',
  'views/UpdatePanel.vue',
  'views/AiSettingsPanel.vue',
  'views/GameConfigPanel.vue',
]

const compiled = new Map()
let passed = 0
function ok(name) {
  passed += 1
  console.log(`  ok - ${name}`)
}

for (const relative of files) {
  const file = path.join(d1Dir, relative)
  const source = fs.readFileSync(file, 'utf8')
  const parsed = parse(source, { filename: file })
  assert.deepEqual(parsed.errors, [], `${relative}: parse errors ${JSON.stringify(parsed.errors)}`)
  assert.ok(parsed.descriptor.template, `${relative}: template block`)
  const script = compileScript(parsed.descriptor, { id: relative })
  const template = compileTemplate({
    source: parsed.descriptor.template.content,
    filename: file,
    id: relative,
    compilerOptions: {
      mode: 'function',
      bindingMetadata: script.bindings,
      isTS: true,
      expressionPlugins: ['typescript'],
    },
  })
  assert.deepEqual(template.errors, [], `${relative}: template errors ${JSON.stringify(template.errors)}`)
  compiled.set(relative, template.code)
}

const required = {
  'App.vue': [
    'module-nav-workbench', 'module-nav-todos', 'module-nav-daily', 'module-nav-settings',
    'ref: "workbenchRef"',
  ],
  'views/WorkbenchView.vue': [
    'workbench-todos-pane', 'workbench-daily-pane', 'daily-plan-module',
    'calendar', 'plan-list', 'ref: "todoPanelRef"',
  ],
  'views/WorkbenchTodoPanel.vue': ['todo-table', 'todo-editor', 'todo-editor-apply', 'todo-editor-cancel'],
  'views/SettingsView.vue': [
    'settings-page-nav', 'settings-page-identity', 'settings-page-terms',
    'settings-page-ai', 'settings-page-games', 'settings-page-backup',
    'settings-page-update', 'settings-override-summary', 'edit-override',
    'preview-override', 'settings-editor-profile', 'settings-editor-apply',
    'settings-editor-cancel', 'settings-backup-embedded',
    'settings-page-update-content',
  ],
  'views/SetupView.vue': ['setup-summary', 'setup-edit-identity', 'setup-edit-term', 'setup-editor-apply'],
  'views/SetupServicesStep.vue': [
    'setup-services', 'setup-ai-base-url', 'setup-ai-model', 'setup-ai-secret',
    'setup-ai-next', 'setup-webdav-choice', 'setup-webdav-url',
    'setup-webdav-username', 'setup-webdav-password', 'setup-webdav-finish',
    'setup-webdav-recommendation',
  ],
  'views/CollaborationPanel.vue': [
    'collaboration-page-nav', 'collaboration-page-connection',
    'collaboration-page-promotion', 'collaboration-page-config',
    'collaboration-layout', 'collaboration-directory',
  ],
  'views/AiSettingsPanel.vue': ['ai-config-editor', 'ai-config-editor-apply', 'ai-prompt-editor', 'ai-prompt-editor-apply'],
  'views/GameConfigPanel.vue': ['game-config-summary', 'game-config-editor', 'game-config-editor-apply', 'game-import-editor'],
  'views/BackupRestorePanel.vue': ['backup-status-table', 'backup-local-backup-table', 'backup-local-restore-table'],
  'views/UpdatePanel.vue': ['update-status-table', 'update-status-operations'],
}
for (const [file, markers] of Object.entries(required)) {
  const code = compiled.get(file)
  for (const marker of markers) {
    assert.ok(code.includes(marker), `${file}: template contains ${marker}`)
  }
}
// The backup page now embeds the real controller via a slot instead of a
// launch card and a duplicate summary table.  Keep coverage of both settings
// navigation/update controls and the standalone setup recovery path.
const settingsSource = fs.readFileSync(
  path.join(d1Dir, 'views/SettingsView.vue'),
  'utf8',
)
assert.ok(
  settingsSource.includes('<slot name="backup-panel"'),
  'SettingsView embeds the real backup panel through its slot',
)
assert.ok(
  settingsSource.includes('settings-backup-embedded'),
  'SettingsView keeps the embedded backup sheet',
)
assert.ok(
  settingsSource.includes('备份与恢复'),
  'SettingsView keeps the Backup & Restore navigation label',
)
assert.ok(
  settingsSource.includes('settings-page-update'),
  'SettingsView exposes update as a first-level page',
)
assert.ok(
  settingsSource.includes('settings-page-update-content'),
  'SettingsView renders the embedded update controller on its own page',
)
assert.equal(
  settingsSource.includes('settings-backup-table'),
  false,
  'SettingsView no longer renders the obsolete duplicate backup summary',
)
assert.equal(
  settingsSource.includes('settings-open-backup-restore'),
  false,
  'SettingsView no longer launches the backup panel as a separate legacy modal',
)

const appSource = fs.readFileSync(path.join(d1Dir, 'App.vue'), 'utf8')
assert.ok(
  appSource.includes('<template #backup-panel>'),
  'App passes the existing controller into the Settings backup slot',
)
assert.match(
  appSource,
  /<BackupRestorePanel[\s\S]{0,200}embedded/,
  'the Settings slot mounts the real panel in embedded mode',
)
assert.match(
  appSource,
  /v-if="maintenanceOpen && bootState === 'uninitialized'"/,
  'standalone setup recovery keeps its own dialog path',
)
assert.ok(
  appSource.includes('@open-maintenance="openMaintenance"'),
  'standalone setup still opens the same maintenance controller',
)
const setupSource = fs.readFileSync(path.join(d1Dir, 'views/SetupView.vue'), 'utf8')
assert.match(
  setupSource,
  /data-d1="setup-restore"[\s\S]{0,120}emit\('open-maintenance'\)/,
  'SetupView keeps the standalone restore entry',
)
const panelSource = fs.readFileSync(
  path.join(d1Dir, 'views/BackupRestorePanel.vue'),
  'utf8',
)
assert.match(
  panelSource,
  /embedded\?: boolean/,
  'BackupRestorePanel exposes the embedded prop',
)
assert.ok(
  panelSource.includes("props.embedded ? 'div' : 'el-dialog'"),
  'embedded mode renders inline while the standalone dialog path remains',
)

const todo = fs.readFileSync(path.join(d1Dir, 'views/WorkbenchTodoPanel.vue'), 'utf8')
assert.equal((todo.match(/<template>/g) ?? []).length, 1)
assert.equal((todo.match(/data-d1="todo-title"/g) ?? []).length, 1)
assert.equal((todo.match(/data-d1="todo-save"/g) ?? []).length, 1)
assert.equal((todo.match(/data-d1="todo-editor"/g) ?? []).length, 1)
ok('all D SFCs parse and compile; todo template has no duplicate controls')
console.log(`shell-layout-compile: ${passed} checks passed`)