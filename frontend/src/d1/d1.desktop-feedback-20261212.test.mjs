/**
 * 2026-12-12 teacher feedback source contract.
 *
 * Weekly AI must make materials/columns feedback visible even when the AI pane
 * is closed, offer a bounded one-click "fill blanks only" action, and never
 * confirm a version or resubmit an unknown request.  Daily labels keep the
 * collective objective separate from the weekly-only self-choice objective.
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

const panel = read('views/WeeklyAiPanel.vue')
const editor = read('views/WeeklyPlanEditorView.vue')
const daily = read('views/EditorView.vue')
const candidate = read('views/CandidatePreview.vue')

assert.match(panel, /if \(error\.value\) return \{ text: error\.value, tone: 'error' \}/)
assert.match(panel, /key: 'weekly-ai-error'/)
assert.match(panel, /key: 'query-create', label: '核对原请求'/)
assert.match(panel, /key: 'retry-create', label: '明确重试'/)
assert.match(panel, /key: 'show-candidates', label: '打开 AI 任务与候选'/)
assert.match(panel, /const inlineFeedbackItems = computed/)
assert.match(panel, /completionPending: autoPending/)
assert.match(panel, /weekly-ai-one-click/)
assert.match(panel, /function oneClickProgress/)
assert.match(panel, /\.\.\.inlineFeedbackItems\.value/)
assert.match(editor, /panel\.oneClickProgress\('begin'/)
assert.match(editor, /panel\.oneClickProgress\('update'/)
assert.match(editor, /panel\.oneClickProgress\('failure'/)
assert.match(editor, /panel\.oneClickProgress\('success'/)
assert.match(editor, /showAllAiNotice\(message, 'success', 10_000\)/)
assert.match(editor, /allAiNoticeTone/)
assert.doesNotMatch(editor, /notice\.value = allAiNotice\.value/)
assert.match(editor, /if \(allAiBusy\.value \|\| allAiNotice\.value\)/)
assert.match(editor, /aiStatusTimer = setTimeout/)
assert.match(editor, /clearAllAiNotice\(\)/)
ok('panel-level AI status and inline error/retry feedback stay visible outside the AI pane')

assert.match(panel, /async function generateMissing\(/)
assert.match(panel, /if \(pendingCreate\.value\) \{[\s\S]{0,220}不会自动重发/)
assert.match(panel, /const deadline = Date\.now\(\) \+ 8 \* 60 \* 1000/)
assert.match(panel, /generateMissing,\r?\n  oneClickProgress,\r?\n  refreshBatch,/)
assert.doesNotMatch(panel, /setInterval\([\s\S]{0,200}generateMissing/)
ok('one-click weekly generation is bounded and stops on an unknown create receipt')

assert.match(editor, /data-d1="weekly-ai-all"/)
assert.match(editor, /@click="openGenerateAll"/)
assert.match(editor, /data-d1="weekly-ai-all-confirm"/)
assert.match(editor, /@click="confirmGenerateAll"/)
assert.match(editor, /panel\.generateMissing/)
assert.match(editor, /async function generateMissingMorningTalks/)
assert.match(editor, /createDirectionalRevision/)
const morningQueue = fs.readFileSync(path.join(d1Dir, 'weekly-morning-talk.ts'), 'utf8')
assert.match(morningQueue, /8 \* 60 \* 1000/)
assert.match(morningQueue, /while \(directionalTaskIsLive\(currentTask\.status\)\)/)
assert.match(morningQueue, /await hooks\.createTask/)
assert.match(morningQueue, /await hooks\.save\(\)/)
assert.match(morningQueue, /不会自动重发/)
assert.match(editor, /尚无确认版本|尚未确认版本/)
const confirmStart = editor.indexOf('async function confirmGenerateAll')
const confirmEnd = editor.indexOf('async function', confirmStart + 1)
const confirmBody = editor.slice(confirmStart, confirmEnd)
assert.ok(confirmStart >= 0 && confirmEnd > confirmStart)
assert.doesNotMatch(confirmBody, /controller\.confirm\(/, 'one-click never confirms a version')
assert.doesNotMatch(confirmBody, /retryCreate\(/, 'one-click never automatically resends')
ok('right-rail one-click fills games, morning talks, columns and materials without finalizing')

assert.match(editor, /AI 面板尚未就绪，未发起生成/)
assert.match(editor, /栏目编辑弹窗尚未关闭/)
assert.match(editor, /一键补齐正在进行/)
ok('materials/columns clicks report a specific precondition instead of doing nothing')

assert.match(daily, /group\.group_kind === 'collective' \? '集体目标' : '自选游戏目标（仅周计划使用，日计划 Word 不显示）'/)
assert.match(daily, /group\.group_kind === 'collective' \? '集体目标' : '自选游戏目标（仅周计划使用）'/)
assert.match(candidate, /group\.group_kind === 'collective' \? '集体目标' : '自选游戏目标（仅周计划使用）'/)
ok('daily editing labels keep collective and weekly-only self-choice objectives separate')

console.log(`desktop-feedback-20261212: ${passed} checks passed`)
