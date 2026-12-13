/**
 * 2026-12-02 teacher feedback regression (source contract).
 *
 * Guidance persistence is profile/archive authority, not browser storage;
 * first-run local autosave/backup settings and inline feedback share the
 * existing three-column settings page.
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const d1Dir = path.dirname(fileURLToPath(import.meta.url))
function read(relative) {
  return fs.readFileSync(path.join(d1Dir, relative), 'utf8')
}
let passed = 0
function ok(name) {
  passed += 1
  console.log(`  ok - ${name}`)
}

const guidance = read('views/GuidanceOverlay.vue')
const app = read('App.vue')
const prefs = read('desktopPreferences.ts')
const setupStep = read('views/SetupServicesStep.vue')
const setupView = read('views/SetupView.vue')
const settings = read('views/SettingsView.vue')
const backup = read('backupMaintenance.ts')

assert.doesNotMatch(guidance, /localStorage/, 'guidance never trusts origin-bound browser storage')
assert.match(guidance, /const autoAnnounced = ref\(false\)/)
assert.match(guidance, /function maybeAutoShow\(\)/)
assert.match(guidance, /emit\('auto-seen'\)/)
assert.match(guidance, /autoAnnounced\.value = true[\s\S]{0,120}emit\('auto-seen'\)/)
assert.match(guidance, /function replay\(\): void \{\s*show\(\)/)
assert.match(guidance, /function skip\(\): void \{\s*visible\.value = false/)
ok('guidance marks the first actual automatic display once and keeps manual replay')

assert.match(app, /desktopPreferences\.state\.firstRunGuideSeen !== true/)
assert.match(app, /get_ui_state\?\./)
assert.match(app, /set_ui_state\?\.\(\{ setup_guide_seen: true \}\)/)
assert.match(app, /setup_services_seen/)
assert.match(app, /setupServicesSeen/)
assert.match(app, /:setup-services-seen="setupServicesSeen"/)
assert.match(setupView, /setupServicesSeen \? 'teacher' : 'services'/)
assert.match(setupView, /stage\.value === 'services' && !props\.setupServicesSeen/)
assert.match(setupView, /emit\('services-seen'\)/)
assert.match(app, /!desktopPreferences\.state\.firstRunGuideSeen/)
assert.match(app, /@auto-seen="\(\) => void markGuideSeen\(\)"/)
assert.match(prefs, /firstRunGuideSeen: boolean/)
assert.match(prefs, /firstRunGuideSeen: value\.firstRunGuideSeen === true/)
ok('archive/profile and pre-profile setup guidance flags are durable authorities')

assert.match(setupStep, /data-d1="setup-local-settings"/)
assert.match(setupStep, /data-d1="setup-auto-save"/)
assert.match(setupStep, /data-d1="setup-backup-enabled"/)
assert.match(setupStep, /data-d1="setup-backup-choose-folder"/)
assert.match(setupStep, /data-d1="setup-backup-time"/)
assert.match(setupStep, /data-d1="setup-backup-interval"/)
assert.match(setupStep, /data-d1="setup-backup-encryption"/)
assert.match(setupStep, /data-d1="setup-backup-password"/)
assert.match(setupStep, /data-d1="setup-backup-plaintext-ack"/)
assert.match(setupStep, /LOCAL_BACKUP_DEFAULT_INTERVAL_HOURS/)
assert.match(setupStep, /每次按计划创建完整备份/)
assert.match(setupStep, /未配置 WebDAV 或 Nextcloud 时/)
assert.match(setupStep, /createNextcloudHost/)
assert.match(setupStep, /getNextcloudConfig/)
assert.match(setupStep, /data-d1="setup-local-no-cloud-recommendation"/)
assert.match(setupStep, /尚未配置 WebDAV 或 Nextcloud，建议开启本地自动保存和每小时完整备份/)
assert.match(setupStep, /data-d1="setup-cloud-targets"/)
assert.match(setupStep, /data-d1="setup-nextcloud-config-error"/)
assert.match(setupStep, /localBackupManagedElsewhere/)
assert.match(setupStep, /localBackupTouched\.value/)
assert.match(setupStep, /localBackupWasEnabled\.value/)
assert.match(backup, /encrypted: input\.explicit_plaintext !== true/)
ok('first-run wizard collects autosave and local full-backup choices')

assert.match(settings, /data-d1="settings-page-feedback"/)
assert.match(settings, /data-d1="settings-page-feedback-content"[\s\S]{0,900}<FeedbackPanel/)
assert.match(settings, /data-d1="settings-feedback-rail"/)
assert.match(settings, /data-d1="feedback-submit-rail"/)
assert.match(settings, /submit-in-rail/)
assert.match(settings, /未发送内容不会写入本机档案/)
assert.doesNotMatch(settings, /settings-open-feedback" :disabled="frozen" @click="emit\('open-feedback'\)/)
assert.match(settings, /data-d1="settings-page-feedback"[\s\S]{0,600}setSettingsPage\('feedback'\)/)
assert.match(settings, /个人数据安全/)
assert.doesNotMatch(app, /data-d1="feedback-dialog"/)
assert.match(app, /function openFeedback\(\): void \{\s*openSettingsView\('feedback'\)/)
ok('feedback is one inline settings page from both entries; about rename is preserved')

const identityStart = settings.indexOf('data-d1="settings-page-identity-content"')
const railStart = settings.indexOf('data-d1="settings-page-rail"')
assert.ok(identityStart >= 0 && railStart > identityStart)
const identity = settings.slice(identityStart, railStart)
const rail = settings.slice(railStart)
assert.match(identity, /data-d1="settings-identity-header"[\s\S]{0,600}data-d1="edit-profile"/)
assert.match(identity, /data-d1="settings-identity-header"[\s\S]{0,600}data-d1="edit-class"/)
assert.match(identity, /编辑姓名与园所/)
assert.match(identity, /编辑当前班级/)
assert.doesNotMatch(rail, /data-d1="edit-profile"/)
assert.doesNotMatch(rail, /data-d1="edit-class"/)
assert.match(rail, /data-d1="preview-profile"/)
assert.match(rail, /data-d1="confirm-class"/)
assert.match(rail, /data-d1="cancel-draft"/)
ok('identity edit buttons live in the content column; the rail keeps confirm/cancel only')

// The embedded backup/restore explanation must stay provider-neutral so a
// fresh Nextcloud-OFF install never advertises a component it lacks.
const backupBlock = settings.slice(
  settings.indexOf('data-d1="settings-backup-embedded"'),
  settings.indexOf('data-d1="settings-page-update-content"'),
)
assert.ok(backupBlock.length > 0)
assert.match(backupBlock, /data-d1="settings-backup-intro"/)
assert.match(settings, /case 'webdav-backup'/)
assert.match(settings, /case 'local-backup'/)
assert.match(settings, /case 'local-restore'/)
assert.match(settings, /case 'webdav-restore'/)

assert.doesNotMatch(backupBlock, /backup-nextcloud-summary|备份到 Nextcloud/)
ok('embedded backup explanation stays provider-neutral without Nextcloud')

console.log(`desktop-feedback-20261202: ${passed} checks passed`)
